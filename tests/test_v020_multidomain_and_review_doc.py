"""Tests for novel-name v0.2.0: multi-domain miners, graded GitHub, review-md."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx
from typer.testing import CliRunner

from naming_engine.cli import app
from naming_engine.generators import list_generators
from naming_engine.generators.wikipedia_miner import WikipediaDomainMiner
from naming_engine.generators.wiktionary_miner import WiktionaryEtymologyMiner
from naming_engine.profiles import available_profiles, load_profile
from naming_engine.verifiers.github import GitHubVerifier

runner = CliRunner()


def test_v020_plugins_and_profiles_registered() -> None:
    gens = list_generators()
    assert "wikipedia_miner" in gens
    assert "wiktionary_miner" in gens
    profs = available_profiles()
    assert "python-package" in profs
    assert "web-ui" in profs
    py_prof = load_profile("python-package")
    assert "crates" not in [s for t in py_prof.verification["tiers"] for s in t["surfaces"]]


@respx.mock
def test_wikipedia_and_wiktionary_miners_emit_provenance() -> None:
    respx.get("https://en.wikipedia.org/w/api.php").mock(
        return_value=httpx.Response(
            200,
            json={
                "query": {
                    "search": [
                        {"title": "Cybersyn", "snippet": "Cybernetic operations room"},
                        {"title": "Delphic", "snippet": "Oracle of Delphi"},
                    ]
                }
            },
        )
    )
    respx.get("https://en.wiktionary.org/w/api.php").mock(
        return_value=httpx.Response(
            200,
            json={
                "query": {
                    "search": [
                        {"title": "winnow", "snippet": "To separate grain from chaff"},
                    ]
                }
            },
        )
    )
    prof = load_profile("python-package")
    brief = {"seeds": ["fleet"], "domains": ["history"]}
    wiki_seeds = list(WikipediaDomainMiner().generate(brief, prof, budget=5))
    assert any(
        s.name == "cybersyn" and s.generation_meta["source"] == "wikipedia"
        for s in wiki_seeds
    )
    wikt_seeds = list(WiktionaryEtymologyMiner().generate({"seeds": ["sift"]}, prof, budget=5))
    assert any(
        s.name == "winnow" and s.generation_meta["source"] == "wiktionary"
        for s in wikt_seeds
    )


@pytest.mark.asyncio
@respx.mock
async def test_github_verifier_grades_archived_and_stale_repos_as_weak_collision() -> None:
    respx.get("https://api.github.com/search/repositories").mock(
        return_value=httpx.Response(
            200,
            json={
                "total_count": 1,
                "items": [
                    {
                        "name": "seaglass",
                        "full_name": "someone/seaglass",
                        "stargazers_count": 524,
                        "archived": True,
                        "fork": False,
                        "pushed_at": "2021-09-20T00:00:00Z",
                        "description": "Old archived repo",
                    }
                ],
            },
        )
    )
    async with httpx.AsyncClient() as client:
        res = await GitHubVerifier(auth_header="").check_batch(
            ["seaglass"], client, {"github_taken_min_stars": 50, "github_soft_min_stars": 5}
        )
    assert len(res) == 1
    assert res[0].status == "soft_collision"
    assert res[0].evidence["grade"] == "weak_collision"
    assert res[0].evidence["exact_hits"][0]["archived"] is True


def test_review_md_export_import_and_transcript_roundtrip(tmp_path: Path) -> None:
    db_url = f"sqlite:///{tmp_path / 'test.db'}"
    res = runner.invoke(
        app,
        ["init", "-p", "demo", "--profile", "python-package", "-d", "Demo tool", "--db", db_url],
    )
    assert res.exit_code == 0, res.output

    res_rev = runner.invoke(
        app,
        [
            "review",
            "-p",
            "demo",
            "--name",
            "cybersyn",
            "--verdict",
            "shortlisted",
            "--note",
            "Strong",
            "--db",
            db_url,
        ],
    )
    assert res_rev.exit_code == 0, res_rev.output

    md_path = tmp_path / "review.md"
    md_path.write_text(
        "| Name | Meaning / Connection | Domain | PyPI | npm | Brew "
        "| GitHub (graded) | Verdict | Feedback |\n"
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
        "| `novel-name` | Alliterative | English | available | available | available "
        "| CLEAR | locked | Ship it! |\n",
        encoding="utf-8",
    )
    res_imp = runner.invoke(
        app, ["import-review", "-p", "demo", "-f", str(md_path), "--db", db_url]
    )
    assert res_imp.exit_code == 0, res_imp.output
    assert json.loads(res_imp.output)["reviews_imported"] == 1

    transcript = tmp_path / "transcript.md"
    transcript.write_text(
        "- Rejected: `skatt`, `batea` (opaque foreign words)\n"
        "- Hard no: no misleading astronomy domains\n"
        "- Locked: `novel-name`\n",
        encoding="utf-8",
    )
    res_tr = runner.invoke(
        app, ["import-transcript", "-p", "demo", "-f", str(transcript), "--db", db_url]
    )
    assert res_tr.exit_code == 0, res_tr.output
    data = json.loads(res_tr.output)
    assert data["reviews"] >= 3
    assert data["taste_rules"] >= 1
