"""Scalable multi-source open lexical corpus ingestion (`nn sync-corpora`).

Ingests free, openly licensed lexical sources into the shared `lexical_corpus`
and `corpus_sources` tables in StorageAdapter:
- Kaikki / Wiktionary JSONL.gz extracts (CC-BY-SA-4.0)
- Open English WordNet via `wn` (CC-BY-4.0)
- Wikipedia domain glossaries via MediaWiki API (CC-BY-SA-4.0)
- Coined short-root forms with explicit source and root provenance (`derived`)

Raw dumps are placed on `/mnt/data4t/novel-name-corpora` when mounted and
writable, otherwise under `~/.cache/novel-name/corpora`.
"""

from __future__ import annotations

import contextlib
import gzip
import json
import os
import re
import unicodedata
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from naming_engine.corpus import DEFAULT_COINAGE_ROOTS
from naming_engine.index_snapshots import LocalRegistrySnapshots
from naming_engine.lexicon import cmu_entries, english
from naming_engine.quality import assess_quality, estimate_syllables, quality_lexicon
from naming_engine.storage.adapter import StorageAdapter
from naming_engine.verifiers import DEFAULT_USER_AGENT

KAIKKI_LICENSE = "CC-BY-SA-4.0"
OEWN_LICENSE = "CC-BY-4.0"
WIKIPEDIA_LICENSE = "CC-BY-SA-4.0"
COINED_LICENSE = "derived"

WIKIPEDIA_API_URL = "https://en.wikipedia.org/w/api.php"

# Map ISO code -> (Kaikki URL directory/file name, human name).
KAIKKI_LANGUAGES: dict[str, tuple[str, str]] = {
    "en": ("English", "English"),
    "it": ("Italian", "Italian"),
    "la": ("Latin", "Latin"),
    "el": ("Greek", "Greek"),
    "ja": ("Japanese", "Japanese"),
    "es": ("Spanish", "Spanish"),
    "fr": ("French", "French"),
    "de": ("German", "German"),
    "fi": ("Finnish", "Finnish"),
    "sv": ("Swedish", "Swedish"),
    "no": ("Norwegian", "Norwegian"),
    "da": ("Danish", "Danish"),
}

# 50+ curated Wikipedia domain glossaries spanning science, craft, nature, and engineering.
WIKIPEDIA_GLOSSARIES: tuple[tuple[str, str], ...] = (
    ("Glossary of physics", "physics"),
    ("Glossary of astronomy", "astronomy"),
    ("Glossary of geology", "geology"),
    ("Glossary of botany", "botany"),
    ("Glossary of biology", "biology"),
    ("Glossary of chemistry", "chemistry"),
    ("Glossary of mathematics", "mathematics"),
    ("Glossary of engineering", "engineering"),
    ("Glossary of architecture", "architecture"),
    ("Glossary of nautical terms (A–L)", "nautical"),
    ("Glossary of nautical terms (M–Z)", "nautical"),
    ("Glossary of musical terminology", "music"),
    ("Glossary of metallurgy", "metallurgy"),
    ("Glossary of optics", "optics"),
    ("Glossary of weaving", "weaving"),
    ("Glossary of woodworking", "woodworking"),
    ("Glossary of ceramics", "ceramics"),
    ("Glossary of typography", "typography"),
    ("Glossary of meteorology", "meteorology"),
    ("Glossary of geography terms (A–M)", "geography"),
    ("Glossary of geography terms (N–Z)", "geography"),
    ("Glossary of ecology", "ecology"),
    ("Glossary of forestry", "forestry"),
    ("Glossary of mycology", "mycology"),
    ("Glossary of entomology terms", "entomology"),
    ("Glossary of ornithology", "ornithology"),
    ("Glossary of ichthyology", "ichthyology"),
    ("Glossary of climbing terms", "climbing"),
    ("Glossary of sailing", "nautical"),
    ("Glossary of aerospace engineering", "aerospace"),
    ("Glossary of civil engineering", "engineering"),
    ("Glossary of mechanical engineering", "engineering"),
    ("Glossary of electrical and electronics engineering", "electronics"),
    ("Glossary of computer science", "computing"),
    ("Glossary of artificial intelligence", "ai"),
    ("Glossary of graph theory", "mathematics"),
    ("Glossary of topology", "mathematics"),
    ("Glossary of algebra", "mathematics"),
    ("Glossary of geometry", "mathematics"),
    ("Glossary of calculus", "mathematics"),
    ("Glossary of quantum computing", "physics"),
    ("Glossary of classical physics", "physics"),
    ("Glossary of thermodynamics", "physics"),
    ("Glossary of acoustics", "acoustics"),
    ("Glossary of robotics", "robotics"),
    ("Glossary of genetics", "biology"),
    ("Glossary of cellular and molecular biology", "biology"),
    ("Glossary of virology", "biology"),
    ("Glossary of hydrology", "hydrology"),
    ("Glossary of mineralogy", "mineralogy"),
    ("Glossary of geomorphology", "geology"),
    ("Glossary of cartography", "cartography"),
    ("Glossary of textile manufacturing", "textiles"),
    ("Glossary of bookbinding", "craft"),
    ("Glossary of origami", "craft"),
)

# Canonical field tags recognized in Wiktionary topics/categories.
_TOPIC_TO_FIELD: dict[str, str] = {
    "physics": "physics",
    "quantum mechanics": "physics",
    "thermodynamics": "physics",
    "electromagnetism": "physics",
    "mechanics": "physics",
    "optics": "optics",
    "astronomy": "astronomy",
    "astrophysics": "astronomy",
    "geology": "geology",
    "mineralogy": "mineralogy",
    "botany": "botany",
    "plants": "botany",
    "biology": "biology",
    "zoology": "biology",
    "ecology": "ecology",
    "chemistry": "chemistry",
    "mathematics": "mathematics",
    "geometry": "mathematics",
    "algebra": "mathematics",
    "architecture": "architecture",
    "nautical": "nautical",
    "sailing": "nautical",
    "music": "music",
    "metallurgy": "metallurgy",
    "weaving": "weaving",
    "textiles": "textiles",
    "woodworking": "woodworking",
    "carpentry": "woodworking",
    "horology": "horology",
    "typography": "typography",
    "printing": "typography",
    "meteorology": "meteorology",
    "weather": "meteorology",
    "computing": "computing",
    "computer science": "computing",
    "engineering": "engineering",
    "acoustics": "acoustics",
    "ceramics": "ceramics",
    "pottery": "ceramics",
    "forestry": "forestry",
    "cartography": "cartography",
    "navigation": "nautical",
    "geography": "geography",
    "hydrology": "hydrology",
}

_WN_LEXNAME_TO_FIELD: dict[str, str] = {
    "noun.phenomenon": "physics",
    "noun.process": "physics",
    "noun.substance": "chemistry",
    "noun.plant": "botany",
    "noun.animal": "biology",
    "noun.object": "geology",
    "noun.artifact": "craft",
    "noun.shape": "mathematics",
    "noun.quantity": "mathematics",
    "noun.attribute": "general",
    "noun.cognition": "cognition",
    "noun.communication": "communication",
    "noun.location": "geography",
    "noun.time": "horology",
    "noun.act": "general",
    "noun.state": "general",
}

_ALLOWED_POS: frozenset[str] = frozenset({"noun", "adj", "verb", "adv", "intj", "root", "coined"})
_SKIP_SENSE_TAGS: frozenset[str] = frozenset(
    {
        "form-of",
        "alt-of",
        "inflection-of",
        "obsolete",
        "archaic",
        "dated",
        "misspelling",
        "abbreviation",
        "initialism",
        "acronym",
        "romanization",
        "eye-dialect",
        "pronunciation-spelling",
    }
)
_SKIP_GLOSS_SUBSTRINGS: tuple[str, ...] = (
    "inflection of",
    "conjugation of",
    "declension of",
    "plural of",
    "singular of",
    "past tense of",
    "present tense of",
    "future tense of",
    "participle of",
    "gerund of",
    "subjunctive",
    "indicative",
    "imperative",
    "optative",
    "connegative",
    "nominative",
    "genitive",
    "dative",
    "accusative",
    "ablative",
    "vocative",
    "locative",
    "partitive",
    "inessive",
    "elative",
    "illative",
    "adessive",
    "allative",
    "essive",
    "translative",
    "first-person",
    "second-person",
    "third-person",
    "first/third-person",
    "superlative of",
    "comparative of",
    "feminine of",
    "masculine of",
    "neuter of",
    "diminutive of",
    "augmentative of",
    "alternative spelling of",
    "alternative form of",
    "obsolete spelling of",
    "obsolete form of",
    "archaic form of",
    "rōmaji transcription of",
    "romaji transcription of",
    "misspelling of",
    "eye dialect of",
    "pronunciation spelling of",
    "only used in ",
    "surname",
    "a male given name",
    "a female given name",
)


def _is_inflection_sense(sense: dict[str, Any]) -> bool:
    if sense.get("form_of") or sense.get("alt_of"):
        return True
    tags = {str(t).strip().lower() for t in (sense.get("tags") or []) if isinstance(t, str)}
    return bool(tags & _SKIP_SENSE_TAGS)


def _is_inflection_gloss(gloss: str) -> bool:
    low = gloss.lower()
    return any(needle in low for needle in _SKIP_GLOSS_SUBSTRINGS)

_WIKI_TERM_RE = re.compile(
    r"(?:^|\n)(?:;\s*(?:\{\{(?:term|anchor|vanchor)\|)?([A-Za-z][A-Za-z-]{2,20})|\{\{term\|([A-Za-z][A-Za-z-]{2,20}))",
    re.MULTILINE,
)
_WIKI_DEF_RE = re.compile(r"\n:\s*(.+)")
_WIKI_MARKUP_RE = re.compile(r"\[\[(?:[^|\]]+\|)?([^\]]+)\]\]|\{\{[^}]+\}\}|'{2,3}|<[^>]+>")

_VOWEL_SWAPS: tuple[tuple[str, str], ...] = (
    ("e", "i"),
    ("i", "e"),
    ("o", "a"),
    ("a", "o"),
    ("u", "o"),
)
_CLEAN_ENDINGS: tuple[str, ...] = ("a", "o", "i", "ta", "to", "st", "on", "is")
_BLEND_TAILS: tuple[str, ...] = ("on", "is", "en", "ar", "or", "um", "ix", "al")


@dataclass(frozen=True)
class RawCorpusItem:
    word: str
    source: str
    language: str
    meaning: str
    sound_spelling: str
    license: str
    field: str
    pos: str
    roots_json: dict[str, Any]


def fold_to_ascii_slug(raw: str) -> str | None:
    """Fold diacritics to ASCII and return a clean lowercase alphabetic word, or None."""
    text = raw.strip()
    if not text or any(ch.isupper() for ch in text):
        # Skip proper nouns / capitalized acronyms.
        return None
    folded = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    folded = folded.strip().lower()
    if not folded or not folded.isalpha() or not folded.isascii():
        return None
    return folded


def resolve_corpora_dump_dir(override: Path | None = None) -> Path:
    """Use /mnt/data4t/novel-name-corpora when mounted and writable, else ~/.cache."""
    if override is not None:
        override.mkdir(parents=True, exist_ok=True)
        return override
    env_dir = os.environ.get("NOVEL_NAME_CORPORA_DIR")
    if env_dir:
        path = Path(env_dir)
        path.mkdir(parents=True, exist_ok=True)
        return path
    data4t = Path("/mnt/data4t")
    if data4t.is_dir() and os.path.ismount(data4t) and os.access(data4t, os.W_OK):
        target = data4t / "novel-name-corpora"
        target.mkdir(parents=True, exist_ok=True)
        return target
    xdg = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    fallback = Path(xdg) / "novel-name" / "corpora"
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def kaikki_download_url(lang_code: str) -> str:
    lang_dir, _ = KAIKKI_LANGUAGES[lang_code]
    return f"https://kaikki.org/dictionary/{lang_dir}/kaikki.org-dictionary-{lang_dir}.jsonl.gz"


def kaikki_dump_path(dump_dir: Path, lang_code: str) -> Path:
    lang_dir, _ = KAIKKI_LANGUAGES[lang_code]
    return dump_dir / "kaikki" / f"{lang_dir}.jsonl.gz"


def ensure_kaikki_dump(
    lang_code: str,
    dump_dir: Path,
    *,
    force: bool = False,
    transport: httpx.BaseTransport | None = None,
) -> Path:
    """Return local path to Kaikki JSONL.gz dump, streaming download only if missing."""
    path = kaikki_dump_path(dump_dir, lang_code)
    if path.is_file() and path.stat().st_size > 0 and not force:
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    url = kaikki_download_url(lang_code)
    tmp_path = path.with_suffix(".jsonl.gz.part")
    with (
        httpx.Client(
            timeout=httpx.Timeout(120.0, connect=15.0),
            headers={"User-Agent": DEFAULT_USER_AGENT},
            transport=transport,
            follow_redirects=True,
        ) as client,
        client.stream("GET", url) as resp,
    ):
        resp.raise_for_status()
        with tmp_path.open("wb") as handle:
            for chunk in resp.iter_bytes(chunk_size=1 << 16):
                if chunk:
                    handle.write(chunk)
    tmp_path.replace(path)
    return path


def _extract_kaikki_field(entry: dict[str, Any], senses: list[dict[str, Any]]) -> str:
    topics: list[str] = []
    for sense in senses:
        for t in sense.get("topics") or []:
            if isinstance(t, str):
                topics.append(t.lower())
    for cat in entry.get("categories") or []:
        if isinstance(cat, dict):
            name = str(cat.get("name") or "").lower()
            topics.append(name)
        elif isinstance(cat, str):
            topics.append(cat.lower())
    for topic in topics:
        if topic in _TOPIC_TO_FIELD:
            return _TOPIC_TO_FIELD[topic]
        for key, field in _TOPIC_TO_FIELD.items():
            if key in topic:
                return field
    return "general"


def _extract_kaikki_sound(entry: dict[str, Any]) -> str:
    for sound in entry.get("sounds") or []:
        if not isinstance(sound, dict):
            continue
        for key in ("ipa", "enpr", "zh-pron", "roman"):
            val = sound.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()[:100]
    return ""


def _extract_kaikki_word(entry: dict[str, Any], lang_code: str) -> str | None:
    raw_word = str(entry.get("word") or "").strip()
    if raw_word and raw_word.isascii():
        return fold_to_ascii_slug(raw_word)
    if lang_code in ("ja", "el"):
        for form in entry.get("forms") or []:
            if not isinstance(form, dict):
                continue
            tags = [str(t).lower() for t in (form.get("tags") or [])]
            if "romanization" in tags or "transliteration" in tags:
                candidate = str(form.get("form") or "").strip()
                slug = fold_to_ascii_slug(candidate)
                if slug:
                    return slug
        return None
    if raw_word:
        return fold_to_ascii_slug(raw_word)
    return None


def iter_kaikki_jsonl(
    dump_path: Path,
    lang_code: str,
    *,
    max_items: int | None = None,
) -> Iterator[RawCorpusItem]:
    """Stream-parse a Kaikki Wiktionary .jsonl or .jsonl.gz file."""
    source = f"kaikki:{lang_code}"
    opener = gzip.open if dump_path.suffix == ".gz" else open
    emitted = 0
    with opener(dump_path, "rt", encoding="utf-8", errors="ignore") as handle:
        for line in handle:
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if not isinstance(entry, dict):
                continue
            pos = str(entry.get("pos") or "").strip().lower()
            if pos not in _ALLOWED_POS:
                continue
            word = _extract_kaikki_word(entry, lang_code)
            if not word:
                continue
            senses = [s for s in (entry.get("senses") or []) if isinstance(s, dict)]
            meaning = ""
            for sense in senses:
                if _is_inflection_sense(sense):
                    continue
                glosses = sense.get("glosses") or sense.get("raw_glosses") or []
                for g in glosses:
                    g_clean = str(g).strip()
                    if not g_clean:
                        continue
                    if _is_inflection_gloss(g_clean):
                        continue
                    meaning = g_clean[:260]
                    break
                if meaning:
                    break
            if not meaning:
                continue
            field = _extract_kaikki_field(entry, senses)
            sound = _extract_kaikki_sound(entry)
            yield RawCorpusItem(
                word=word,
                source=source,
                language=lang_code,
                meaning=meaning,
                sound_spelling=sound,
                license=KAIKKI_LICENSE,
                field=field,
                pos=pos,
                roots_json={},
            )
            emitted += 1
            if max_items is not None and emitted >= max_items:
                return


def iter_oewn_entries(*, max_items: int | None = None) -> Iterator[RawCorpusItem]:
    """Yield single-word entries from Open English WordNet with CMUdict sound spellings."""
    wn_en = english()
    cmu = cmu_entries()
    seen: set[str] = set()
    emitted = 0
    for pos_code, pos_name in (("n", "noun"), ("a", "adj"), ("v", "verb")):
        for synset in wn_en.synsets(pos=pos_code):
            definition = (synset.definition() or "").strip()[:260]
            if not definition:
                continue
            lexname = str(getattr(synset, "lexname", lambda: "")() or "")
            field = _WN_LEXNAME_TO_FIELD.get(lexname, "general")
            for lemma in synset.lemmas():
                word = fold_to_ascii_slug(lemma)
                if not word or word in seen:
                    continue
                seen.add(word)
                phones = cmu.get(word)
                sound = " ".join(phones[0]) if phones else ""
                yield RawCorpusItem(
                    word=word,
                    source="oewn",
                    language="en",
                    meaning=definition,
                    sound_spelling=sound,
                    license=OEWN_LICENSE,
                    field=field,
                    pos=pos_name,
                    roots_json={},
                )
                emitted += 1
                if max_items is not None and emitted >= max_items:
                    return


def _strip_wiki_markup(raw: str) -> str:
    cleaned = _WIKI_MARKUP_RE.sub(r"\1", raw)
    return re.sub(r"\s+", " ", cleaned).strip()


def parse_wikipedia_glossary_wikitext(
    wikitext: str,
    field: str,
    *,
    source: str = "wikipedia:glossary",
) -> list[RawCorpusItem]:
    """Extract defined single-word glossary terms and short meanings from Wikipedia wikitext."""
    items: list[RawCorpusItem] = []
    seen: set[str] = set()
    for match in _WIKI_TERM_RE.finditer(wikitext):
        raw_term = match.group(1) or match.group(2) or ""
        word = fold_to_ascii_slug(raw_term)
        if not word or word in seen:
            continue
        tail = wikitext[match.end() : match.end() + 400]
        def_match = _WIKI_DEF_RE.search(tail)
        meaning = _strip_wiki_markup(def_match.group(1))[:260] if def_match else f"{field} term"
        if not meaning:
            meaning = f"{field} term"
        seen.add(word)
        items.append(
            RawCorpusItem(
                word=word,
                source=source,
                language="en",
                meaning=meaning,
                sound_spelling="",
                license=WIKIPEDIA_LICENSE,
                field=field,
                pos="noun",
                roots_json={},
            )
        )
    return items


def sync_wikipedia_glossaries(
    dump_dir: Path,
    *,
    glossaries: Sequence[tuple[str, str]] = WIKIPEDIA_GLOSSARIES,
    glossary_limit: int = 50,
    force: bool = False,
    transport: httpx.BaseTransport | None = None,
) -> tuple[list[RawCorpusItem], Path, int]:
    """Fetch (or reuse cached) Wikipedia Glossary of * pages and parse domain terms."""
    cache_file = dump_dir / "wikipedia" / "glossaries.json"
    selected = list(glossaries[: max(1, glossary_limit)])
    pages_data: list[dict[str, str]] = []

    if cache_file.is_file() and cache_file.stat().st_size > 0 and not force:
        try:
            loaded = json.loads(cache_file.read_text(encoding="utf-8"))
            if isinstance(loaded, list) and loaded:
                pages_data = loaded
        except ValueError:
            pages_data = []

    if not pages_data:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        with httpx.Client(
            timeout=httpx.Timeout(30.0, connect=10.0),
            headers={"User-Agent": DEFAULT_USER_AGENT},
            transport=transport,
            follow_redirects=True,
        ) as client:
            for offset in range(0, len(selected), 10):
                batch = selected[offset : offset + 10]
                title_to_field = {title: field for title, field in batch}
                params = {
                    "action": "query",
                    "prop": "revisions",
                    "rvprop": "content",
                    "rvslots": "main",
                    "titles": "|".join(title_to_field.keys()),
                    "format": "json",
                    "formatversion": "2",
                }
                try:
                    resp = client.get(WIKIPEDIA_API_URL, params=params)
                    if resp.status_code != 200:
                        continue
                    data = resp.json()
                except Exception:
                    continue
                for page in (data.get("query") or {}).get("pages") or []:
                    title = str(page.get("title") or "")
                    revs = page.get("revisions") or []
                    if not revs:
                        continue
                    slots = (revs[0].get("slots") or {}).get("main") or {}
                    content = str(slots.get("content") or "")
                    if not content:
                        continue
                    field = title_to_field.get(title, "general")
                    pages_data.append({"title": title, "field": field, "wikitext": content})
        cache_file.write_text(json.dumps(pages_data), encoding="utf-8")

    items: list[RawCorpusItem] = []
    for page in pages_data:
        items.extend(
            parse_wikipedia_glossary_wikitext(
                page.get("wikitext", ""),
                page.get("field", "general"),
            )
        )
    dump_bytes = cache_file.stat().st_size if cache_file.is_file() else 0
    return items, cache_file, dump_bytes


def generate_coined_corpus_items(
    base_roots: Sequence[tuple[str, str, str, str]] | None = None,
    *,
    min_length: int = 4,
    max_length: int = 7,
) -> list[RawCorpusItem]:
    """Generate coined clippings, riffs, suffix forms, and short blends with visible roots.

    Each tuple in `base_roots` is `(root_word, gloss, field, language)`.
    """
    roots: list[tuple[str, str, str, str]] = [
        (r, g, "engineering", "en") for r, g in DEFAULT_COINAGE_ROOTS
    ]
    if base_roots:
        roots.extend(base_roots)

    seen: set[str] = set()
    out: list[RawCorpusItem] = []

    def _emit(
        word: str,
        meaning: str,
        field: str,
        method: str,
        root_words: list[str],
        origin_langs: list[str],
    ) -> None:
        slug = fold_to_ascii_slug(word)
        if not slug or slug in seen:
            return
        if not (min_length <= len(slug) <= max_length):
            return
        seen.add(slug)
        out.append(
            RawCorpusItem(
                word=slug,
                source="coined",
                language="multi" if len(set(origin_langs)) > 1 else origin_langs[0],
                meaning=meaning[:260],
                sound_spelling="",
                license=COINED_LICENSE,
                field=field or "general",
                pos="coined",
                roots_json={
                    "roots": root_words,
                    "method": method,
                    "source_words": root_words,
                    "origin_languages": sorted(set(origin_langs)),
                },
            )
        )

    short_stems: list[tuple[str, str, str, str]] = []
    for raw_root, gloss, field, lang in roots:
        base = fold_to_ascii_slug(raw_root)
        if not base or len(base) < 4:
            continue
        short_stems.append((base[:4], base, field, lang))
        # Clippings + clean endings
        for cut in (4, 5, 6):
            if cut < len(base):
                stem = base[:cut]
                _emit(
                    stem,
                    f"clipping of {lang} '{base}' ({gloss})",
                    field,
                    "clipping",
                    [base],
                    [lang],
                )
                if stem[-1] not in "aeiouy":
                    for end in _CLEAN_ENDINGS:
                        _emit(
                            stem + end,
                            f"coined from {lang} '{base}' + '-{end}' ({gloss})",
                            field,
                            "suffix",
                            [base, end],
                            [lang],
                        )
        # Single-vowel riffs on short stems
        short = base[:6] if len(base) > 6 else base
        for idx, ch in enumerate(short):
            for src, dst in _VOWEL_SWAPS:
                if ch == src:
                    riffed = short[:idx] + dst + short[idx + 1 :]
                    if riffed != base:
                        _emit(
                            riffed,
                            f"phonetic riff of {lang} '{base}' ({gloss})",
                            field,
                            "riff",
                            [base],
                            [lang],
                        )

    # Short root joins / blends (4-letter stem + crisp ending tail)
    for stem, base, field, lang in short_stems[:250]:
        if stem[-1] in "aeiouy":
            continue
        for tail in _BLEND_TAILS:
            _emit(
                stem + tail,
                f"joined root '{stem}' (from {lang} '{base}') + '-{tail}'",
                field,
                "blend",
                [base, tail],
                [lang],
            )
    return out


def _passes_length_and_sound_rules(
    word: str,
    *,
    min_length: int,
    max_length: int,
    max_syllables: int,
    lexicon: frozenset[str],
) -> bool:
    if not (min_length <= len(word) <= max_length):
        return False
    if estimate_syllables(word) > max_syllables:
        return False
    report = assess_quality(word, max_syllables=max_syllables, lexicon=lexicon)
    return report.pass_gate


def _filter_stream(
    items: Iterable[RawCorpusItem],
    *,
    snapshots: LocalRegistrySnapshots | None,
    min_length: int,
    max_length: int,
    max_syllables: int,
    lexicon: frozenset[str],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Apply Stage 1 (local registry O(1)) then Stage 2 (length & sound rules) with counts."""
    raw_in = 0
    after_registry = 0
    after_length_sound = 0
    kept: dict[tuple[str, str, str], dict[str, Any]] = {}
    now = datetime.now(UTC)

    for item in items:
        raw_in += 1
        if snapshots is not None:
            taken = snapshots.taken_surfaces(item.word)
            if any(s != "homebrew" for s in taken):
                continue
        after_registry += 1

        if not _passes_length_and_sound_rules(
            item.word,
            min_length=min_length,
            max_length=max_length,
            max_syllables=max_syllables,
            lexicon=lexicon,
        ):
            continue
        after_length_sound += 1

        key = (item.word, item.source, item.language)
        if key not in kept:
            kept[key] = {
                "word": item.word,
                "source": item.source,
                "language": item.language,
                "meaning": item.meaning,
                "sound_spelling": item.sound_spelling,
                "license": item.license,
                "field": item.field,
                "pos": item.pos,
                "roots_json": item.roots_json,
                "synced_at": now,
            }

    counts = {
        "raw_in": raw_in,
        "after_registry_filter": after_registry,
        "dropped_registry": raw_in - after_registry,
        "after_length_sound_filter": after_length_sound,
        "dropped_length_sound": after_registry - after_length_sound,
        "deduped_out": len(kept),
    }
    return list(kept.values()), counts


def sync_corpora(
    store: StorageAdapter,
    *,
    sources: Sequence[str] | None = None,
    dump_dir: Path | None = None,
    cache_dir: Path | None = None,
    glossary_limit: int = 50,
    min_length: int = 4,
    max_length: int = 9,
    max_syllables: int = 2,
    skip_registry_filter: bool = False,
    max_per_source: int | None = None,
    force_download: bool = False,
    low_priority: bool = True,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Ingest open lexical sources into `lexical_corpus` with bulk pre-filtering and receipts.

    Default sources: `oewn`, `wikipedia:glossary`, `kaikki:it`, `kaikki:la`, `kaikki:ja`, `coined`.
    Any `kaikki:<lang>` in `KAIKKI_LANGUAGES` can be requested via `sources`.
    """
    if low_priority and hasattr(os, "nice"):
        with contextlib.suppress(OSError):
            os.nice(10)

    resolved_dump_dir = resolve_corpora_dump_dir(dump_dir)
    snapshots = None if skip_registry_filter else LocalRegistrySnapshots.load(cache_dir)
    lexicon = quality_lexicon()

    requested = list(
        sources
        if sources is not None
        else ("oewn", "wikipedia:glossary", "kaikki:it", "kaikki:la", "kaikki:ja", "coined")
    )

    totals = {
        "raw_in": 0,
        "after_registry_filter": 0,
        "dropped_registry": 0,
        "after_length_sound_filter": 0,
        "dropped_length_sound": 0,
        "stored_rows": 0,
    }
    source_reports: list[dict[str, Any]] = []
    coined_seed_roots: list[tuple[str, str, str, str]] = []
    total_dump_bytes = 0
    now = datetime.now(UTC)

    non_coined = [s for s in requested if s != "coined"]
    include_coined = "coined" in requested

    for src in non_coined:
        src_clean = src.strip().lower()
        dump_path_str = ""
        dump_bytes = 0
        url = ""
        lic = ""
        lang = "en"

        if src_clean == "oewn":
            url = "https://en-word.net/"
            lic = OEWN_LICENSE
            lang = "en"
            raw_iter: Iterable[RawCorpusItem] = iter_oewn_entries(max_items=max_per_source)
        elif src_clean in ("wikipedia", "wikipedia:glossary"):
            src_clean = "wikipedia:glossary"
            url = WIKIPEDIA_API_URL
            lic = WIKIPEDIA_LICENSE
            lang = "en"
            wiki_items, wiki_path, dump_bytes = sync_wikipedia_glossaries(
                resolved_dump_dir,
                glossary_limit=glossary_limit,
                force=force_download,
                transport=transport,
            )
            if max_per_source is not None:
                wiki_items = wiki_items[:max_per_source]
            dump_path_str = str(wiki_path)
            raw_iter = wiki_items
        elif src_clean.startswith("kaikki:"):
            lang = src_clean.split(":", 1)[1].strip().lower()
            if lang not in KAIKKI_LANGUAGES:
                raise ValueError(
                    f"Unsupported Kaikki language {lang!r}. "
                    f"Supported: {', '.join(sorted(KAIKKI_LANGUAGES))}"
                )
            url = kaikki_download_url(lang)
            lic = KAIKKI_LICENSE
            dump_path = ensure_kaikki_dump(
                lang,
                resolved_dump_dir,
                force=force_download,
                transport=transport,
            )
            dump_path_str = str(dump_path)
            dump_bytes = dump_path.stat().st_size if dump_path.is_file() else 0
            raw_iter = iter_kaikki_jsonl(dump_path, lang, max_items=max_per_source)
        else:
            raise ValueError(
                f"Unknown corpus source {src!r}. "
                "Use oewn, wikipedia:glossary, kaikki:<lang>, or coined."
            )

        rows, counts = _filter_stream(
            raw_iter,
            snapshots=snapshots,
            min_length=min_length,
            max_length=max_length,
            max_syllables=max_syllables,
            lexicon=lexicon,
        )
        stored = store.replace_lexical_source(src_clean, rows)
        total_dump_bytes += dump_bytes

        # Harvest up to 120 domain-tagged roots per source for coined root blends/riffs.
        harvested = 0
        for r in rows:
            if r["field"] != "general" or r["language"] != "en":
                coined_seed_roots.append((r["word"], r["meaning"][:80], r["field"], r["language"]))
                harvested += 1
                if harvested >= 120:
                    break

        store.upsert_corpus_source(
            {
                "source": src_clean,
                "language": lang,
                "url": url,
                "license": lic,
                "dump_path": dump_path_str,
                "dump_bytes": dump_bytes,
                "raw_count": counts["raw_in"],
                "kept_count": stored,
                "synced_at": now,
            }
        )
        source_reports.append(
            {
                "source": src_clean,
                "language": lang,
                "license": lic,
                "url": url,
                "dump_path": dump_path_str,
                "dump_bytes": dump_bytes,
                **counts,
                "stored_rows": stored,
            }
        )
        for k in (
            "raw_in",
            "after_registry_filter",
            "dropped_registry",
            "after_length_sound_filter",
            "dropped_length_sound",
        ):
            totals[k] += counts[k]
        totals["stored_rows"] += stored

    if include_coined:
        coined_items = generate_coined_corpus_items(
            coined_seed_roots,
            min_length=min_length,
            max_length=min(max_length, 7),
        )
        if max_per_source is not None:
            coined_items = coined_items[:max_per_source]
        rows, counts = _filter_stream(
            coined_items,
            snapshots=snapshots,
            min_length=min_length,
            max_length=max_length,
            max_syllables=max_syllables,
            lexicon=lexicon,
        )
        stored = store.replace_lexical_source("coined", rows)
        store.upsert_corpus_source(
            {
                "source": "coined",
                "language": "multi",
                "url": "local:coined",
                "license": COINED_LICENSE,
                "dump_path": "",
                "dump_bytes": 0,
                "raw_count": counts["raw_in"],
                "kept_count": stored,
                "synced_at": now,
            }
        )
        source_reports.append(
            {
                "source": "coined",
                "language": "multi",
                "license": COINED_LICENSE,
                "url": "local:coined",
                "dump_path": "",
                "dump_bytes": 0,
                **counts,
                "stored_rows": stored,
            }
        )
        for k in (
            "raw_in",
            "after_registry_filter",
            "dropped_registry",
            "after_length_sound_filter",
            "dropped_length_sound",
        ):
            totals[k] += counts[k]
        totals["stored_rows"] += stored

    return {
        "dump_dir": str(resolved_dump_dir),
        "dump_bytes": total_dump_bytes,
        "registry_snapshots": snapshots.summary() if snapshots is not None else None,
        "stages": {
            "raw_in": totals["raw_in"],
            "after_registry_filter": totals["after_registry_filter"],
            "dropped_registry": totals["dropped_registry"],
            "after_length_sound_filter": totals["after_length_sound_filter"],
            "dropped_length_sound": totals["dropped_length_sound"],
            "stored_rows": totals["stored_rows"],
        },
        "sources": source_reports,
        "corpus_summary": store.lexical_corpus_summary(),
    }
