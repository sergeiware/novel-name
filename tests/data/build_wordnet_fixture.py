"""Cut the Open English WordNet down to the part the tests need.

Run where oewn:2024 is installed: uv run python tests/data/build_wordnet_fixture.py
"""

from __future__ import annotations

import gzip
import tempfile
from pathlib import Path

import wn
from wn import lmf

from naming_engine import relevance, tone

TARGET = Path(__file__).resolve().parent / "oewn-subset.xml.gz"
SEEDS = """
rig tether keel helm tiller trellis frame mast rudder yoke harness cradle anchor spine hub ward
paddle wheel barn storm relay post mail
"""
CONTROLS = """
canfield clothier costumed costume coursing course creaking creak famished famish loathing loathe
shortage spring bed be canvas crisp plumb slur foreskin whore coolie prison barnstorm paddlewheel
shitstorm shit rigging storms coop idly rigidly
"""
MARKERS = (tone.ETHNIC_SLUR, tone.VULGARISM, tone.DISPARAGEMENT, *tone.SEXUAL_ROOTS)


def wanted_synsets() -> set[str]:
    net = wn.Wordnet("oewn:2024")
    keep: set[str] = set()
    for root in tone.SEXUAL_ROOTS:
        tone._below(net.synset(root), keep)
    keep.update(MARKERS)
    for reached in relevance._seed_reach(tuple(SEEDS.split()), 2).values():
        keep.update(i for i, reach in reached.items() if reach.strength >= 0.2)
    for word in (SEEDS + CONTROLS).split():
        keep.update(s.id for s in net.synsets(word))
    return keep


def main() -> None:
    keep = wanted_synsets()
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "oewn.xml"
        wn.export(wn.lexicons(lexicon="oewn:2024"), source)
        resource = lmf.load(source, progress_handler=None)
        lexicon = resource["lexicons"][0]
        for entry in lexicon["entries"]:
            entry["senses"] = [s for s in entry["senses"] if s["synset"] in keep]
        lexicon["entries"] = [e for e in lexicon["entries"] if e["senses"]]
        senses = {s["id"] for e in lexicon["entries"] for s in e["senses"]}
        known = keep | senses
        lexicon["synsets"] = [s for s in lexicon["synsets"] if s["id"] in keep]
        for item in [s for e in lexicon["entries"] for s in e["senses"]] + lexicon["synsets"]:
            item["relations"] = [r for r in item.get("relations", []) if r["target"] in known]
            item["examples"] = []
        for synset in lexicon["synsets"]:
            synset["members"] = [m for m in synset.get("members", []) if m in senses]
        lexicon["frames"] = []
        for entry in lexicon["entries"]:
            for sense in entry["senses"]:
                sense["subcat"] = []
        smaller = Path(folder) / "subset.xml"
        lmf.dump(resource, smaller)
        with TARGET.open("wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as out:
            out.write(smaller.read_bytes())
    print(len(lexicon["synsets"]), "synsets,", TARGET.stat().st_size, "bytes")


if __name__ == "__main__":
    main()
