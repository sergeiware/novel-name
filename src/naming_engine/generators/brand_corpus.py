"""Cross-industry iconic brand, company, studio, and world-noun corpus."""

from __future__ import annotations

import json
import re
from pathlib import Path

import httpx

WIKIDATA_SPARQL_URL = "https://query.wikidata.org/sparql"
CACHE_DIR = Path.home() / ".cache" / "novel-name" / "wikidata"
WORD_RE = re.compile(r"^[a-z]{4,9}$")

# Curated cross-industry exemplar names across consumer, hardware, design, food,
# hospitality, publishing, media, games, sports, automotive, and software.
CROSS_INDUSTRY_EXEMPLARS: tuple[str, ...] = (
    # Consumer, hardware, watches, audio, stationery, outdoor
    "kodak",
    "sonos",
    "lego",
    "ikea",
    "brio",
    "roku",
    "miele",
    "tumi",
    "oura",
    "yeti",
    "muji",
    "kinto",
    "dyson",
    "smeg",
    "leica",
    "tudor",
    "nomos",
    "oris",
    "seiko",
    "casio",
    "korg",
    "moog",
    "fender",
    "gibson",
    "yamaha",
    "brembo",
    "tissot",
    "omega",
    "rado",
    "lamy",
    "kaweco",
    "rhodia",
    "aesop",
    "veja",
    "hoka",
    "rapha",
    "rivian",
    "lucid",
    "acura",
    "lexus",
    "volvo",
    "saab",
    "lancia",
    "ducati",
    "vespa",
    "braun",
    "vitra",
    "knoll",
    "flos",
    "artek",
    "hay",
    "alessi",
    "zwilling",
    "staub",
    "lodge",
    "weber",
    "osprey",
    "salomon",
    "filson",
    "barbour",
    "rimowa",
    "polene",
    "sezan",
    # Food, coffee, hospitality, studios, publishing, media
    "noma",
    "oatly",
    "illy",
    "verve",
    "onyx",
    "maldon",
    "aperol",
    "amaro",
    "fernet",
    "nikka",
    "hibiki",
    "eataly",
    "aman",
    "soho",
    "hoxton",
    "pixar",
    "ghibli",
    "mubi",
    "faber",
    "knopf",
    "vogue",
    "wired",
    "kinfolk",
    "cereal",
    "taschen",
    "phaidon",
    "bose",
    "klipsch",
    "focal",
    "rega",
    "naim",
    "grado",
    "shure",
    "rode",
    "elgato",
    "wacom",
    "garmin",
    "suunto",
    "polar",
    "whoop",
    "peloton",
    "strava",
    "komoot",
    "alltrails",
    # Games, tabletop, sports, studios
    "atari",
    "sega",
    "capcom",
    "konami",
    "bandai",
    "namco",
    "valve",
    "steam",
    "riot",
    "bungie",
    "larian",
    "klei",
    "mojang",
    "zelda",
    "kirby",
    "pikmin",
    "halo",
    "quake",
    "myst",
    "hades",
    "pyre",
    "ori",
    "tunic",
    "braid",
    "limbo",
    "abzu",
    "sable",
    "dredge",
    "catan",
    "azul",
    "root",
    "scythe",
    "dixit",
    "coup",
    "hanabi",
    "jaipur",
    "hive",
    "shogi",
    "padel",
    "polo",
    "kendo",
    "judo",
    "sumo",
    # Tech, AI, OSS, finance, companies
    "stripe",
    "linear",
    "vercel",
    "figma",
    "notion",
    "loom",
    "retool",
    "turso",
    "convex",
    "modal",
    "prefect",
    "dagster",
    "cohere",
    "mistral",
    "cursor",
    "ghostty",
    "atuin",
    "zellij",
    "marimo",
    "hono",
    "vite",
    "astro",
    "svelte",
    "nuxt",
    "remix",
    "deno",
    "ruff",
    "gleam",
    "elixir",
    "erlang",
    "odin",
    "julia",
    "scala",
    "kotlin",
    "swift",
    "rust",
    "mojo",
    "triton",
    "ollama",
    "tauri",
    "wails",
    "caddy",
    "envoy",
    "istio",
    "cilium",
    "falco",
    "vault",
    "consul",
    "nomad",
    "pulumi",
    "helm",
    "argo",
    "flux",
    "keda",
    "nats",
    "kafka",
    "pulsar",
    "polars",
    "arrow",
    "milvus",
    "qdrant",
    "chroma",
    "meili",
    "loki",
    "tempo",
    "mimir",
    "sentry",
    "plaid",
    "brex",
    "ramp",
    "carta",
    "gusto",
    "deel",
    "asana",
    "trello",
    "coda",
    "miro",
    "mural",
    "framer",
    "klarna",
    "adyen",
    "monzo",
    "wise",
    "kraken",
    "solana",
    "cosmos",
    "aptos",
    "monad",
    "plasmon",
    "tecta",
    "togi",
    "flok",
    "strunk",
    "coral",
    "canton",
    "kestrel",
    "plaza",
    "sesame",
)

WIKIDATA_CATEGORIES: dict[str, tuple[str, str]] = {
    "brands": ("Q431289", "global brand or company"),
    "winds": ("Q8094", "named regional wind"),
    "minerals": ("Q7946", "mineral or gemstone"),
    "instruments": ("Q34379", "musical instrument"),
    "games": ("Q131436", "board or tabletop game"),
    "stars": ("Q523", "named star"),
    "islands": ("Q23442", "island"),
    "dishes": ("Q746549", "culinary dish or food"),
}


def load_cached_wikidata_category(category: str) -> list[str] | None:
    path = CACHE_DIR / f"{category}.json"
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [str(w) for w in data if isinstance(w, str)]
    except (OSError, ValueError):
        return None
    return None


def fetch_wikidata_category(category: str, *, limit: int = 250, timeout: float = 8.0) -> list[str]:
    """Fetch crisp single-word ASCII labels for a Wikidata class, cached locally."""
    cached = load_cached_wikidata_category(category)
    if cached is not None:
        return cached
    spec = WIKIDATA_CATEGORIES.get(category)
    if not spec:
        return []
    qid, _ = spec
    query = (
        "SELECT DISTINCT ?label WHERE { "
        f"?item wdt:P31 wd:{qid} . "
        "?item rdfs:label ?label . "
        'FILTER(LANG(?label) = "en") '
        'FILTER(REGEX(?label, "^[A-Za-z]{4,9}$")) '
        f"}} LIMIT {limit}"
    )
    try:
        resp = httpx.get(
            WIKIDATA_SPARQL_URL,
            params={"query": query, "format": "json"},
            headers={"User-Agent": "novel-name/0.3 (https://github.com/sergeiware/novel-name)"},
            timeout=timeout,
        )
        resp.raise_for_status()
        bindings = resp.json().get("results", {}).get("bindings", [])
    except Exception:
        return []
    words = sorted(
        {
            str(b.get("label", {}).get("value", "")).strip().lower()
            for b in bindings
            if WORD_RE.match(str(b.get("label", {}).get("value", "")).strip().lower())
        }
    )
    if words:
        try:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            (CACHE_DIR / f"{category}.json").write_text(
                json.dumps(words, indent=2), encoding="utf-8"
            )
        except OSError:
            pass
    return words


def combined_brand_corpus(*, include_cached_wikidata: bool = True) -> tuple[str, ...]:
    """Return the deduplicated cross-industry training corpus."""
    pool = set(CROSS_INDUSTRY_EXEMPLARS)
    if include_cached_wikidata:
        for cat in ("brands", "winds", "minerals", "games", "stars"):
            cached = load_cached_wikidata_category(cat)
            if cached:
                pool.update(cached)
    return tuple(sorted(w for w in pool if WORD_RE.match(w)))
