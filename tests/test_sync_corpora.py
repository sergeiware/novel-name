"""Tests for multi-source open lexical corpus ingestion (`nn sync-corpora`)."""

from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any

import httpx
from typer.testing import CliRunner

from naming_engine import corpora
from naming_engine.cli import app
from naming_engine.corpus import build_industrial_corpus_with_provenance
from naming_engine.index_snapshots import (
    write_crates_snapshot,
    write_homebrew_snapshot,
    write_pypi_snapshot,
)
from naming_engine.storage.adapter import StorageAdapter


def _write_gz_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        for rec in records:
            handle.write(json.dumps(rec) + "\n")


def _wiki_mock_transport() -> httpx.MockTransport:
    wikitext = (
        "; {{term|albedo}}\n"
        ": Measure of diffuse reflection of solar radiation.\n"
        "; {{term|baryon}}\n"
        ": Composite subatomic particle made of three quarks.\n"
        "; {{term|pypitaken}}\n"
        ": Already taken on PyPI so registry stage must drop it.\n"
        "; {{term|supercalifragilistic}}\n"
        ": Too long for the length and sound stage.\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if (request.url.host or "") == "en.wikipedia.org":
            titles = (request.url.params.get("titles") or "").split("|")
            pages = [
                {
                    "title": titles[0],
                    "revisions": [{"slots": {"main": {"content": wikitext}}}],
                }
            ]
            return httpx.Response(200, json={"query": {"pages": pages}}, request=request)
        return httpx.Response(404, request=request)

    return httpx.MockTransport(handler)


def test_kaikki_parser_handles_italian_diacritics_and_japanese_romanization(tmp_path: Path) -> None:
    it_path = tmp_path / "kaikki" / "Italian.jsonl.gz"
    _write_gz_jsonl(
        it_path,
        [
            {
                "word": "lènto",
                "pos": "adj",
                "sounds": [{"ipa": "/ˈlɛn.to/"}],
                "senses": [{"glosses": ["slow, steady tempo"], "topics": ["music"]}],
            },
            {
                "word": "lenti",
                "pos": "adj",
                "senses": [{"glosses": ["plural of lento"]}],
            },
        ],
    )
    it_items = list(corpora.iter_kaikki_jsonl(it_path, "it"))
    assert len(it_items) == 1
    assert it_items[0].word == "lento"
    assert it_items[0].field == "music"
    assert it_items[0].sound_spelling == "/ˈlɛn.to/"
    assert it_items[0].license == "CC-BY-SA-4.0"

    ja_path = tmp_path / "kaikki" / "Japanese.jsonl.gz"
    _write_gz_jsonl(
        ja_path,
        [
            {
                "word": "光",
                "pos": "noun",
                "forms": [{"form": "hikari", "tags": ["romanization"]}],
                "sounds": [{"ipa": "[çikaɾi]"}],
                "senses": [{"glosses": ["light, radiance"], "topics": ["optics"]}],
            },
            {
                "word": "hikari",
                "pos": "romanization",
                "senses": [{"glosses": ["Rōmaji transcription of ひかり"]}],
            },
        ],
    )
    ja_items = list(corpora.iter_kaikki_jsonl(ja_path, "ja"))
    assert len(ja_items) == 1
    assert ja_items[0].word == "hikari"
    assert ja_items[0].language == "ja"
    assert ja_items[0].field == "optics"
    assert ja_items[0].meaning == "light, radiance"


def test_sync_corpora_staged_filtering_licences_coined_roots_and_provenance(
    tmp_path: Path,
) -> None:
    store = StorageAdapter(f"sqlite:///{tmp_path / 'naming.db'}")
    store.init_db()

    cache_dir = tmp_path / "cache"
    write_pypi_snapshot({"pypitaken", "bento"}, cache_dir)
    write_crates_snapshot({"cratetaken"}, cache_dir)
    write_homebrew_snapshot(set(), set(), cache_dir)

    dump_dir = tmp_path / "dumps"
    _write_gz_jsonl(
        dump_dir / "kaikki" / "Italian.jsonl.gz",
        [
            {
                "word": "forza",
                "pos": "noun",
                "sounds": [{"ipa": "/ˈfɔr.t͡sa/"}],
                "senses": [{"glosses": ["strength, structural force"], "topics": ["physics"]}],
            },
            {
                "word": "cratetaken",
                "pos": "noun",
                "senses": [{"glosses": ["taken on crates.io"]}],
            },
            {
                "word": "electromagnetismo",
                "pos": "noun",
                "senses": [{"glosses": ["too long word"], "topics": ["physics"]}],
            },
        ],
    )

    report = corpora.sync_corpora(
        store,
        sources=["wikipedia:glossary", "kaikki:it", "coined"],
        dump_dir=dump_dir,
        cache_dir=cache_dir,
        glossary_limit=1,
        low_priority=False,
        transport=_wiki_mock_transport(),
    )

    st = report["stages"]
    assert st["raw_in"] > 0
    assert st["dropped_registry"] >= 2  # pypitaken + cratetaken
    assert st["after_registry_filter"] == st["raw_in"] - st["dropped_registry"]
    assert st["after_length_sound_filter"] == (
        st["after_registry_filter"] - st["dropped_length_sound"]
    )
    assert st["stored_rows"] > 0
    assert report["dump_dir"] == str(dump_dir)
    assert report["dump_bytes"] > 0

    # Verify licence ledger in corpus_sources
    src_map = {row["source"]: row for row in store.list_corpus_sources()}
    assert src_map["kaikki:it"]["license"] == "CC-BY-SA-4.0"
    assert src_map["wikipedia:glossary"]["license"] == "CC-BY-SA-4.0"
    assert src_map["coined"]["license"] == "derived"

    # Verify stored lexical + coined rows and visible coined roots
    stored_words = {r["word"]: r for r in store.iter_lexical_corpus()}
    assert "forza" in stored_words
    assert stored_words["forza"]["language"] == "it"
    assert stored_words["forza"]["field"] == "physics"
    assert stored_words["forza"]["sound_spelling"] == "/ˈfɔr.t͡sa/"
    assert "pypitaken" not in stored_words
    assert "cratetaken" not in stored_words

    coined_rows = store.iter_lexical_corpus(sources=["coined"])
    assert coined_rows
    sample_coined = coined_rows[0]
    assert sample_coined["license"] == "derived"
    assert sample_coined["roots_json"].get("roots")
    assert sample_coined["roots_json"].get("method") in ("clipping", "suffix", "riff", "blend")

    # Verify corpus.py pulls from StorageAdapter with provenance and never touches review queue
    prov = build_industrial_corpus_with_provenance(
        store=store,
        include_system_dict=False,
    )
    prov_by_word = {r["word"]: r for r in prov}
    assert "forza" in prov_by_word
    assert prov_by_word["forza"]["source"] == "kaikki:it"
    assert prov_by_word["forza"]["language"] == "it"
    assert store.list_projects() == []


def test_cli_sync_corpora_and_corpora_status(tmp_path: Path) -> None:
    db_url = f"sqlite:///{tmp_path / 'cli.db'}"
    dump_dir = tmp_path / "dumps"
    _write_gz_jsonl(
        dump_dir / "kaikki" / "Latin.jsonl.gz",
        [
            {
                "word": "tectum",
                "pos": "noun",
                "sounds": [{"ipa": "/ˈtek.tum/"}],
                "senses": [{"glosses": ["roof, protective shelter"], "topics": ["architecture"]}],
            },
            {
                "word": "lumen",
                "pos": "noun",
                "sounds": [{"ipa": "/ˈluː.men/"}],
                "senses": [{"glosses": ["light, opening"], "topics": ["optics"]}],
            },
        ],
    )
    runner = CliRunner()
    env = {"NO_COLOR": "1", "TERM": "dumb"}

    r_sync = runner.invoke(
        app,
        [
            "sync-corpora",
            "--sources",
            "kaikki:la,coined",
            "--dump-dir",
            str(dump_dir),
            "--skip-registry-filter",
            "--db",
            db_url,
            "--json",
        ],
        env=env,
    )
    assert r_sync.exit_code == 0, r_sync.output
    data = json.loads(r_sync.output)
    assert data["stages"]["stored_rows"] > 0
    assert any(s["source"] == "kaikki:la" for s in data["sources"])

    r_status = runner.invoke(
        app,
        ["corpora-status", "--db", db_url],
        env=env,
    )
    assert r_status.exit_code == 0, r_status.output
    assert "lexical_corpus:" in r_status.output
    assert "kaikki:la" in r_status.output
    assert "CC-BY-SA-4.0" in r_status.output


def test_kaikki_parser_drops_form_of_and_foreign_grammatical_inflections(tmp_path: Path) -> None:
    dump_path = tmp_path / "kaikki" / "Spanish.jsonl.gz"
    _write_gz_jsonl(
        dump_path,
        [
            {
                "word": "quejen",
                "pos": "verb",
                "senses": [
                    {
                        "glosses": [
                            "only used in se quejen, third-person plural "
                            "present subjunctive of quejarse"
                        ],
                        "tags": ["form-of"],
                        "form_of": [{"word": "quejarse"}],
                    }
                ],
            },
            {
                "word": "saileet",
                "pos": "noun",
                "senses": [{"glosses": ["nominative plural of säile"]}],
            },
            {
                "word": "wittere",
                "pos": "verb",
                "senses": [{"glosses": ["first/third-person singular subjunctive I"]}],
            },
            {
                "word": "sailioi",
                "pos": "verb",
                "senses": [{"glosses": ["present active indicative connegative"]}],
            },
            {
                "word": "brisa",
                "pos": "noun",
                "sounds": [{"ipa": "/ˈbɾi.sa/"}],
                "senses": [{"glosses": ["breeze, gentle wind"], "topics": ["meteorology"]}],
            },
        ],
    )
    items = list(corpora.iter_kaikki_jsonl(dump_path, "es"))
    assert [it.word for it in items] == ["brisa"]
    assert items[0].field == "meteorology"


def test_sync_corpora_replaces_stale_inflection_rows_on_resync(tmp_path: Path) -> None:
    store = StorageAdapter(f"sqlite:///{tmp_path / 'resync.db'}")
    store.init_db()
    store.upsert_lexical_entries(
        [
            {
                "word": "quejen",
                "source": "kaikki:es",
                "language": "es",
                "meaning": "third-person plural present subjunctive",
                "sound_spelling": "",
                "license": "CC-BY-SA-4.0",
                "field": "general",
                "pos": "verb",
                "roots_json": {},
            }
        ]
    )
    dump_dir = tmp_path / "dumps"
    _write_gz_jsonl(
        dump_dir / "kaikki" / "Spanish.jsonl.gz",
        [
            {
                "word": "brisa",
                "pos": "noun",
                "senses": [{"glosses": ["breeze, gentle wind"], "topics": ["meteorology"]}],
            }
        ],
    )
    corpora.sync_corpora(
        store,
        sources=["kaikki:es"],
        dump_dir=dump_dir,
        skip_registry_filter=True,
        low_priority=False,
    )
    words = {r["word"] for r in store.iter_lexical_corpus(sources=["kaikki:es"])}
    assert words == {"brisa"}

