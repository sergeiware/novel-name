"""Stage 2 deterministic lexical, phonetic, history, and taste pre-filter."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from naming_engine.generators.phonetic_synth import syllable_count
from naming_engine.lexicon import base_forms, cmu_entries, compound_parts, is_inflected, lemmas
from naming_engine.models import CandidateSeed, Ranking, TasteRule
from naming_engine.profiles import DomainProfile
from naming_engine.ranking import rank, ranking_settings, relevance_of
from naming_engine.relevance import clean_seeds, related_words
from naming_engine.tone import DEFAULT_MIN_VALENCE, tone_problem

POSIX_BINARIES: frozenset[str] = frozenset(
    {
        "ag",
        "ack",
        "ant",
        "ar",
        "as",
        "at",
        "awk",
        "b2sum",
        "base64",
        "basename",
        "bash",
        "bat",
        "bc",
        "bd",
        "blkid",
        "bun",
        "cal",
        "cargo",
        "cat",
        "cc",
        "cd",
        "chmod",
        "chown",
        "chrt",
        "chroot",
        "cksum",
        "clear",
        "cmp",
        "comm",
        "cp",
        "cron",
        "csplit",
        "curl",
        "cut",
        "date",
        "dc",
        "dd",
        "deno",
        "df",
        "diff",
        "dig",
        "dir",
        "dirname",
        "dmesg",
        "docker",
        "du",
        "echo",
        "ed",
        "env",
        "erl",
        "ex",
        "expr",
        "factor",
        "false",
        "fd",
        "fdisk",
        "file",
        "find",
        "flock",
        "fmt",
        "fold",
        "ftp",
        "fzf",
        "gcc",
        "gdb",
        "gh",
        "ghc",
        "git",
        "go",
        "grep",
        "head",
        "helm",
        "host",
        "iconv",
        "id",
        "iex",
        "ionice",
        "ip",
        "java",
        "javac",
        "join",
        "jq",
        "kill",
        "ld",
        "less",
        "lex",
        "link",
        "ln",
        "look",
        "lp",
        "lpr",
        "ls",
        "lsblk",
        "ltrace",
        "lua",
        "m4",
        "mail",
        "make",
        "man",
        "md5sum",
        "mesg",
        "mix",
        "mkdir",
        "mkfifo",
        "mknod",
        "mktemp",
        "more",
        "mount",
        "mv",
        "mvn",
        "nano",
        "nc",
        "nice",
        "nim",
        "nl",
        "nm",
        "node",
        "nohup",
        "npm",
        "npx",
        "od",
        "paste",
        "patch",
        "perf",
        "perl",
        "php",
        "ping",
        "pip",
        "podman",
        "pr",
        "ps",
        "ptx",
        "pwd",
        "readlink",
        "realpath",
        "renice",
        "reset",
        "rev",
        "rg",
        "rm",
        "rmdir",
        "rsync",
        "ruby",
        "rustc",
        "sbt",
        "scp",
        "screen",
        "sdiff",
        "sed",
        "seq",
        "setsid",
        "sftp",
        "sh",
        "sha1sum",
        "sleep",
        "sort",
        "spell",
        "split",
        "ss",
        "ssh",
        "stat",
        "strace",
        "stty",
        "su",
        "sudo",
        "sum",
        "sync",
        "tac",
        "tail",
        "tar",
        "tee",
        "test",
        "time",
        "tmux",
        "top",
        "touch",
        "tput",
        "tr",
        "true",
        "tsort",
        "tty",
        "umount",
        "uname",
        "uniq",
        "units",
        "unlink",
        "uv",
        "vdir",
        "vi",
        "vim",
        "w",
        "wall",
        "watch",
        "wc",
        "wget",
        "who",
        "write",
        "xargs",
        "yacc",
        "yes",
        "zig",
        "zip",
        "zsh",
    }
)

ASCII_SLUG_RE = re.compile(r"^[a-z][a-z0-9-]*[a-z0-9]$|^[a-z]$")
CONSONANT_RUN_RE = re.compile(r"[bcdfghjklmnpqrstvwxz]+")
VOWEL_GROUP_RE = re.compile(r"[aeiouy]+")
HOME_ROW = set("asdfghjklertuiopncm")


def estimate_syllables(word: str) -> int:
    clean = re.sub(r"[^a-z]", "", word.lower())
    if not clean:
        return 0
    entries = cmu_entries()
    if clean in entries:
        return syllable_count(entries[clean][0])
    groups = len(VOWEL_GROUP_RE.findall(clean))
    if clean.endswith("e") and groups > 1:
        groups -= 1
    return max(1, groups)


def levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ch_a in enumerate(a, start=1):
        curr = [i]
        for j, ch_b in enumerate(b, start=1):
            cost = 0 if ch_a == ch_b else 1
            curr.append(min(curr[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


def phonetic_quality_score(word: str, suite_anchors: set[str] | None = None) -> float:
    clean = re.sub(r"[^a-z]", "", word.lower())
    if not clean:
        return 0.0
    vowels = sum(1 for ch in clean if ch in "aeiouy")
    vowel_ratio = vowels / len(clean)
    vowel_score = max(0.0, 1.0 - abs(vowel_ratio - 0.38) * 2.2)

    max_cluster = max((len(m.group(0)) for m in CONSONANT_RUN_RE.finditer(clean)), default=0)
    cluster_score = 1.0 if max_cluster <= 2 else (0.65 if max_cluster == 3 else 0.2)

    ergo_score = sum(1 for ch in clean if ch in HOME_ROW) / len(clean)
    syls = estimate_syllables(clean)
    syl_score = 1.0 if syls <= 2 else (0.75 if syls == 3 else 0.4)

    sep_score = 1.0
    if suite_anchors:
        min_dist = min((levenshtein(clean, anchor) for anchor in suite_anchors), default=5)
        if min_dist <= 1:
            sep_score = 0.2
        elif min_dist == 2:
            sep_score = 0.7

    score = (
        0.30 * vowel_score
        + 0.25 * cluster_score
        + 0.20 * syl_score
        + 0.15 * ergo_score
        + 0.10 * sep_score
    )
    return round(min(1.0, max(0.0, score)), 4)


@dataclass
class PrefilterOutcome:
    kept: list[tuple[CandidateSeed, float]]
    dropped: dict[str, int]
    rankings: dict[str, Ranking] = field(default_factory=dict)


def _matches_exclude_rule(norm: str, rule: TasteRule) -> bool:
    pat = rule.pattern_or_text.strip()
    if not pat:
        return False
    low = pat.lower()
    if rule.rule_type == "exact":
        return norm == low
    if rule.rule_type == "prefix":
        return norm.startswith(low)
    if rule.rule_type == "suffix":
        return norm.endswith(low)
    if rule.rule_type == "regex":
        return bool(re.search(pat, norm))
    return False


def _normal_word(word: str) -> bool:
    """A word people both write and say. CMUdict alone also lists thousands of surnames."""
    return word in cmu_entries() and (word in lemmas() or bool(base_forms(word)))


def prefilter_candidates(
    seeds: list[CandidateSeed],
    profile: DomainProfile,
    *,
    excluded_history: set[str] | None = None,
    taste_rules: list[TasteRule] | None = None,
    suite_anchors: set[str] | None = None,
    brief: dict[str, Any] | None = None,
) -> PrefilterOutcome:
    brief = brief or {}
    pf = {**profile.prefilter, **(brief.get("prefilter_overrides") or {})}
    min_len = int(pf.get("min_length", 3))
    max_len = int(pf.get("max_length", 12))
    max_compound_len = max(max_len, int(pf.get("compound_max_length", max_len)))
    drop_inflected = bool(pf.get("drop_inflected", True))
    min_valence = float(pf.get("min_valence", DEFAULT_MIN_VALENCE))
    min_syl = int(pf.get("min_syllables", 1))
    max_syl = int(pf.get("max_syllables", 4))
    ascii_slug = bool(pf.get("ascii_slug_only", True))
    normal_only = bool(pf.get("normal_spelling_only", False))
    ban_posix = bool(pf.get("ban_posix_binaries", False))
    banned_prefixes = [str(p).lower() for p in pf.get("banned_prefixes", [])]
    banned_suffixes = [str(s).lower() for s in pf.get("banned_suffixes", [])]
    max_cluster = int(pf.get("max_consonant_cluster", 4))
    min_vowel_ratio = float(pf.get("min_vowel_ratio", 0.0))
    min_suite_dist = int(pf.get("min_suite_edit_distance", 0))

    history = {h.strip().lower() for h in (excluded_history or set())}
    anchors = {a.strip().lower() for a in (suite_anchors or set())}
    exclude_rules = [r for r in (taste_rules or []) if r.polarity == "exclude"]
    settings = ranking_settings(profile.ranking)
    seed_words = clean_seeds(brief.get("seeds"))
    ties = related_words(brief)
    rankings: dict[str, Ranking] = {}

    kept: list[tuple[CandidateSeed, float]] = []
    dropped: dict[str, int] = {}
    seen: set[str] = set()

    def drop(reason: str) -> None:
        dropped[reason] = dropped.get(reason, 0) + 1

    for seed in seeds:
        norm = seed.normalized_name
        if not norm or norm in seen:
            drop("duplicate")
            continue
        seen.add(norm)
        if norm in history:
            drop("history")
            continue
        if norm in seed_words and not settings["include_seeds"]:
            drop("seed")
            continue
        parts = compound_parts(norm)
        if len(norm) < min_len or len(norm) > (max_compound_len if parts else max_len):
            drop("length")
            continue
        if ascii_slug and not ASCII_SLUG_RE.match(norm):
            drop("slug")
            continue
        if ban_posix and norm in POSIX_BINARIES:
            drop("posix_binary")
            continue
        if any(norm.startswith(p) for p in banned_prefixes):
            drop("banned_prefix")
            continue
        if any(norm.endswith(s) for s in banned_suffixes):
            drop("banned_suffix")
            continue
        if any(_matches_exclude_rule(norm, r) for r in exclude_rules):
            drop("taste_rule")
            continue
        if normal_only and "-" not in norm and not _normal_word(norm) and not parts:
            drop("non_dictionary_spelling")
            continue
        if drop_inflected and is_inflected(norm):
            drop("inflected")
            continue
        problem = tone_problem(norm, min_valence)
        if problem:
            drop(problem)
            continue
        relevance = relevance_of(seed, ties) if seed_words else None
        if (
            relevance is not None
            and relevance < settings["min_relevance"]
            and not settings["keep_unrelated"]
        ):
            drop("unrelated")
            continue
        syls = estimate_syllables(norm)
        if syls < min_syl or syls > max_syl:
            drop("syllables")
            continue
        alpha_only = re.sub(r"[^a-z]", "", norm)
        if alpha_only:
            # Consonants that meet where a compound joins, as in "barnstorm", are easy to say.
            cluster = max(
                (
                    len(m.group(0))
                    for piece in parts or (alpha_only,)
                    for m in CONSONANT_RUN_RE.finditer(piece)
                ),
                default=0,
            )
            if cluster > max_cluster:
                drop("consonant_cluster")
                continue
            v_ratio = sum(1 for ch in alpha_only if ch in "aeiouy") / len(alpha_only)
            # Real words such as "spring" are easy to say with one vowel.
            if v_ratio < min_vowel_ratio and not _normal_word(norm):
                drop("vowel_ratio")
                continue
        if (
            min_suite_dist > 0
            and anchors
            and any(levenshtein(norm, a) < min_suite_dist for a in anchors)
        ):
            drop("too_close_to_suite")
            continue

        score = phonetic_quality_score(norm, anchors)
        kept.append((seed, score))
        rankings[norm] = rank(norm, score, relevance, settings)

    kept.sort(key=lambda item: (-rankings[item[0].normalized_name].score, item[0].normalized_name))
    return PrefilterOutcome(kept=kept, dropped=dropped, rankings=rankings)
