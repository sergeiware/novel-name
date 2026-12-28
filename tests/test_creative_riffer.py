"""Creative generation through the plugin registry and the CLI."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import httpx
import pytest
import yaml
from typer.testing import CliRunner

from naming_engine import dictation, verifiers
from naming_engine.cli import app
from naming_engine.generators import run_generators
from naming_engine.models import CandidateSeed, CollisionResult
from naming_engine.prefilter import prefilter_candidates
from naming_engine.profiles import load_profile
from naming_engine.storage.adapter import StorageAdapter

runner = CliRunner()


def test_registered_generator_riffs_in_five_ways_with_provenance() -> None:
    # The registry exposes raw plugin output, before the CLI ranks or discards it.
    profile = load_profile(
        "oss-creative", overrides={"max_syllables": 3, "prefilter": {"max_syllables": 3}}
    )
    mechanism = "hold queued jobs until a worker is ready"
    frame = {
        "mechanism": mechanism,
        "roots": ["locket"],
        "anchors": ["phaser", "philter"],
        "domains": {
            "craft": ["locket", "spool", "philter"],
            "music": ["phaser", "tempo", "cello"],
        },
        "allow_respellings": True,
        "max_per_domain": 20,
    }
    rows = run_generators(["creative_riffer"], {"frame": frame}, profile, limit=100)
    methods = {row.name: row.generation_meta["method"] for row in rows}
    assert methods["locke"] == methods["ocket"] == methods["ocke"] == "clipping"
    assert methods["filter"] == "phonetic_variant"
    assert {"loket", "celo"}.isdisjoint(methods)
    assert methods["lockempo"] == "portmanteau"
    assert methods["locketa"] == "root_derivation"
    assert methods["spool"] == "cross_domain_transfer"
    assert all(
        4 <= len(row.name) <= 8 and row.name.isascii() and row.name.isalpha() for row in rows
    )
    assert all(mechanism in row.generation_meta["reasoning"] for row in rows)
    assert all(row.generation_meta["domain"] in frame["domains"] for row in rows)
    assert all(row.generation_meta["source_root"] for row in rows)
    for row in rows:
        if row.generation_meta["method"] == "portmanteau":
            assert row.generation_meta["domain"] != row.generation_meta["secondary_domain"]


def test_registered_generator_caps_domains_and_excludes_banned_sources() -> None:
    profile = load_profile("oss-creative")
    frame = {
        "roots": ["bedrock", "phaser"],
        "domains": {
            "geology": ["bedrock", "basalt"],
            "music": ["tempo", "cello", "motet", "phaser"],
            "craft": ["spool", "lathe", "reamer"],
        },
        "banned_surface_domains": ["Geology"],
        "banned_words": ["Tempo"],
        "max_per_domain": 3,
    }
    rows = run_generators(["creative_riffer"], {"frame": frame}, profile, limit=100)
    assert Counter(row.generation_meta["domain"] for row in rows) == {"music": 3, "craft": 3}
    assert all(row.name not in {"tempo", "bedrock", "basalt"} for row in rows)
    assert all(
        row.generation_meta["source_root"] not in {"tempo", "bedrock", "basalt"} for row in rows
    )
    assert all(
        row.generation_meta.get("secondary_root") not in {"tempo", "bedrock", "basalt"}
        for row in rows
    )


def test_registered_generator_uses_seed_fallback_and_diverse_default_lexicon() -> None:
    profile = load_profile("oss-creative")
    rows = run_generators(["creative_riffer"], {"seeds": ["phaser"]}, profile, limit=100)
    transfers = [
        row.generation_meta["domain"]
        for row in rows
        if row.generation_meta["method"] == "cross_domain_transfer"
    ]
    assert len(set(transfers[:6])) == 6
    assert any(
        row.generation_meta["source_root"] == "phaser"
        and row.generation_meta["method"] == "clipping"
        for row in rows
    )


def test_oss_creative_profile_uses_existing_filters_and_verification_tiers() -> None:
    profile = load_profile("oss-creative")
    assert profile.generators == [
        "lexicon_miner",
        "creative_riffer",
        "wordnet_walker",
        "datamuse_expander",
        "wikipedia_miner",
        "wiktionary_miner",
        "wikidata_miner",
    ]
    assert profile.prefilter == {
        "min_length": 4,
        "max_length": 9,
        "compound_max_length": 8,
        "min_syllables": 1,
        "max_syllables": 2,
        "ascii_slug_only": True,
        "normal_spelling_only": False,
        "ban_posix_binaries": True,
        "banned_prefixes": ["ai-"],
        "banned_suffixes": ["ify", "ly", "hq"],
        "max_consonant_cluster": 3,
        "min_vowel_ratio": 0.22,
        "candidate_quality": True,
    }
    assert {tier["name"]: tier["surfaces"] for tier in profile.verification["tiers"]} == {
        "tier1_fast": ["homebrew", "crates", "pypi"],
        "tier2_search": ["github"],
        "tier3_web_brand": ["web_brand"],
    }
    assert profile.verification["github_taken_min_stars"] == 50
    assert profile.verification["github_soft_min_stars"] == 5
    names = [
        "loket",
        "ox",
        "paddlewheel",
        "flock",
        "ai-box",
        "synthify",
        "calmly",
        "gearhq",
        "bräd",
    ]
    result = prefilter_candidates([CandidateSeed(name, "test") for name in names], profile)
    assert not result.kept
    assert result.dropped == {
        "length": 1,
        "clunky_compound": 1,
        "posix_binary": 1,
        "banned_prefix": 1,
        "banned_suffix": 3,
        "tacky_ck_swap": 1,
        "slug": 1,
    }


class DemoSpeaker:
    name = "demo"

    def speak(self, text: str, voice: str) -> dictation.Audio:
        if voice == "en_US-joe-medium" and text.startswith("Open"):
            text = text.replace("darlan", "darlam")
        return dictation.Audio(samples=text, rate=16000)


class DemoTranscriber:
    name = "demo"

    def transcribe(self, audio: dictation.Audio, model: str) -> str:
        text = audio.samples
        for candidate, replacement in {
            "onno": "no",
            "vorlan": "Zentavo",
            "splitto": "Zenta Vo",
            "varlan": "Zentavo" if model == "medium.en" else "Zentiva",
            "farlan": "Zentavo" if text.startswith(("Open", "I")) else "farlan",
            "darlam": "Zentavo" if model == "medium.en" else "darlan",
            "arlano": "Zentavo"
            if text.startswith(("Open", "I")) or (text.startswith("We") and model == "medium.en")
            else "arlano",
        }.items():
            text = text.replace(candidate, replacement)
        return text


class AvailableRegistry:
    default_ttl_days = 1
    surface = "demo"

    async def check_batch(
        self, names: list[str], client: httpx.AsyncClient, config: dict
    ) -> list[CollisionResult]:
        return [CollisionResult(name, self.surface, "available") for name in names]


def use_demo_engines(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(dictation._CUSTOM_SPEAKERS, "piper", DemoSpeaker())
    monkeypatch.setitem(dictation._CUSTOM_TRANSCRIBERS, "faster_whisper", DemoTranscriber())


def cli(*args: str) -> str:
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    return result.output


def test_dictation_cli_suggests_only_consistent_distinctive_slot_replacements(
    storage: StorageAdapter, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_demo_engines(monkeypatch)
    args = ("-p", "demo", "--db", storage.db_url)
    cli("init", *args)
    names = ["onno", "vorlan", "varlan", "farlan", "darlan", "arlano", "splitto", "locket"]
    payload = json.loads(
        cli("dictation", *args, *(arg for name in names for arg in ("--name", name)))
    )
    results = {r["name"]: r for r in payload["results"]}
    assert (results["vorlan"]["status"], results["vorlan"]["suggested_replacement"]) == (
        "failed",
        "zentavo",
    )
    assert results["vorlan"]["replacement_safe"] is True
    assert results["arlano"]["replacement_safe"] is True
    assert results["arlano"]["suggested_replacement"] == "zentavo"
    assert results["darlan"]["status"] == "passed"
    assert results["darlan"]["replacement_safe"] is False
    for name in ["onno", "varlan", "farlan", "splitto"]:
        assert results[name]["status"] == "failed"
        assert results[name]["replacement_safe"] is False
        assert results[name].get("suggested_replacement") is None


@pytest.mark.parametrize("word", ["no", "first", "red", "coral", "button", "water", "core"])
def test_everyday_words_are_never_safe_replacements(
    word: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # This public engine entry point covers the common-word contract without a database per word.
    class CommonWordTranscriber:
        name = "common"

        def transcribe(self, audio: dictation.Audio, model: str) -> str:
            return audio.samples.replace("vorlan", word)

    monkeypatch.setitem(dictation._CUSTOM_SPEAKERS, "demo", DemoSpeaker())
    monkeypatch.setitem(dictation._CUSTOM_TRANSCRIBERS, "common", CommonWordTranscriber())
    settings = dictation.dictation_settings({"speaker": "demo", "transcriber": "common"})
    [result] = dictation.check_names(["vorlan"], settings)
    assert result.as_dict()["replacement_safe"] is False


@pytest.mark.parametrize("extension", ["yaml", "json"])
def test_frame_file_and_profile_switch_flow_to_strict_review(
    storage: StorageAdapter, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extension: str
) -> None:
    use_demo_engines(monkeypatch)
    monkeypatch.setitem(verifiers._CUSTOM_VERIFIERS, "demo", AvailableRegistry())
    args = ("-p", "demo", "--db", storage.db_url)
    brief_file = tmp_path / "brief.yaml"
    brief_file.write_text(
        yaml.safe_dump(
            {
                "description": "Queue work for later delivery",
                "frame": {"roots": ["locket"], "domains": {"craft": ["locket", "spool"]}},
            }
        )
    )
    cli("init", *args, "--brief-file", str(brief_file))
    profile = json.loads(cli("init", *args, "--profile", "oss-creative"))
    assert profile["profile"] == "oss-creative"

    frame_file = tmp_path / f"frame.{extension}"
    mechanism = "hold queued jobs until a worker is ready"
    frame = {"mechanism": mechanism, "domains": {"music": ["cello", "tempo"]}}
    frame_file.write_text(json.dumps(frame) if extension == "json" else yaml.safe_dump(frame))
    generated = json.loads(
        cli(
            "generate",
            *args,
            "--generators",
            "creative_riffer",
            "--frame-file",
            str(frame_file),
        )
    )
    assert generated["inserted"] > 0
    cli("verify", *args, "--surfaces", "demo")
    survivors = json.loads(cli("survivors", *args, "--format", "json"))
    names = [s["name"] for s in survivors]
    assert names
    cli("dictation", *args, *(arg for name in names for arg in ("--name", name)))
    exported = json.loads(cli("export", *args))
    assert exported["project"]["brief"] == {
        "description": "Queue work for later delivery",
        "frame": {
            "mechanism": mechanism,
            "roots": ["locket"],
            "domains": {"craft": ["locket", "spool"], "music": ["cello", "tempo"]},
        },
    }
    review = cli("export", *args, "--format", "review-md", "--require-reasoning")
    assert mechanism in review and any(f"`{name}`" in review for name in names)


def test_invalid_frame_file_fails_without_changing_project(
    storage: StorageAdapter, tmp_path: Path
) -> None:
    args = ("-p", "demo", "--db", storage.db_url)
    cli("init", *args, "--profile", "oss-creative")
    frame_file = tmp_path / "invalid.yaml"
    frame_file.write_text("- this must be a mapping\n")
    result = runner.invoke(app, ["generate", *args, "--frame-file", str(frame_file)])
    assert result.exit_code == 1
    assert "Frame file must contain a mapping" in result.stderr
    assert json.loads(cli("export", *args))["project"]["brief"] == {}
