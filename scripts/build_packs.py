#!/usr/bin/env python3
"""Builds one gzipped catalog pack per language from the TCGdex REST API (see PACKS.md).

Usage:
  python3 scripts/build_packs.py [--languages languages.json] [--out dist]
                                 [--previous previous-index.json] [--only-set ID] [--date YYYY-MM-DD]

Writes into --out: <lang>.json.gz for every language whose content changed, index.json (all languages),
changed.txt (languages to upload) and removed.txt (languages to delete from the release).
Exit code 0 on success, 1 on any error (nothing must be published then).
"""
import argparse
import concurrent.futures
import datetime
import gzip
import hashlib
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.tcgdex.net/v2"
USER_AGENT = "justanothertcgapp-catalog-packs/1 (+https://github.com/mdainelli/justanothertcgapp-catalog)"
SCHEMA_VERSION = 1
CONCURRENCY = 8
RETRIES = 8
LANG_RE = re.compile(r"^[a-z]{2}(-[a-z]{2,4})?$")
# Fields dropped from card details: prices stay live in the app, `updated` would change the hash for no reason.
DROP_CARD_FIELDS = ("pricing", "updated")
RETRY_STATUS = {408, 425, 429, 500, 502, 503, 504}


class BuildError(Exception):
    pass


class NotFound(BuildError):
    """HTTP 404 from TCGdex (e.g. a card listed in a set whose own endpoint does not exist)."""


# A few cards listed in a set can have no detail endpoint on TCGdex (for example "exu-?", Unown "?",
# whose id cannot be requested). They are kept with the brief data from the set list; the build only
# fails when more than this share of a language's cards is missing.
MAX_MISSING_SHARE = 0.01
MIN_MISSING_ALLOWED = 5


def http_get_json(url, retries=RETRIES, sleep=time.sleep, opener=urllib.request.urlopen):
    last = None
    for attempt in range(retries):
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        try:
            with opener(req, timeout=60) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
            if e.code == 404:
                raise NotFound(f"{url}: {last}")
            if e.code not in RETRY_STATUS:
                raise BuildError(f"{url}: {last}")
        except (urllib.error.URLError, TimeoutError, ConnectionError, json.JSONDecodeError) as e:
            last = repr(e)
        sleep(min(2 ** attempt, 30) * 0.5)
    raise BuildError(f"{url}: giving up after {retries} attempts ({last})")


ASSETS = "https://assets.tcgdex.net"
IMAGE_LANGS = ("ja",)  # languages whose missing images are looked up on the TCGdex asset server
IMAGE_CONCURRENCY = 16


def http_head_status(url, retries=RETRIES, sleep=time.sleep, opener=urllib.request.urlopen):
    """HEAD request; returns the HTTP status (200 or 404). Retries 429/5xx/network errors, then raises BuildError."""
    last = None
    for attempt in range(retries):
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
        try:
            with opener(req, timeout=60) as resp:
                return resp.status
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
            if e.code == 404:
                return 404
            if e.code not in RETRY_STATUS:
                raise BuildError(f"{url}: {last}")
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = repr(e)
        sleep(min(2 ** attempt, 30) * 0.5)
    raise BuildError(f"{url}: giving up after {retries} attempts ({last})")


def add_missing_images(lang, sets, cards, head=http_head_status, concurrency=IMAGE_CONCURRENCY, log=print):
    """For cards without `image`, checks the asset server (assets/{lang}/{serie}/{set}/{localId}/low.webp) and, when
    it answers 200, sets the base image URL on the card and on its entry in the set's card list. Returns the count."""
    set_by_id = {s["id"]: s for s in sets}
    todo = []
    for card in cards:
        if card.get("image"):
            continue
        set_id = (card.get("set") or {}).get("id")
        set_doc = set_by_id.get(set_id) or {}
        serie_id = (set_doc.get("serie") or {}).get("id")
        local_id = card.get("localId")
        if not (set_id and serie_id and local_id):
            continue
        todo.append((card, serie_id, set_id, str(local_id)))

    def check(item):
        _, serie_id, set_id, local_id = item
        path = "/".join(path_id(x) for x in (lang, serie_id, set_id, local_id))
        try:
            return head(f"{ASSETS}/{path}/low.webp") == 200
        except BuildError:
            return False  # a flaky asset server must not block the weekly build: retried next week

    with concurrent.futures.ThreadPoolExecutor(concurrency) as pool:
        found = list(pool.map(check, todo))
    added = {}
    for (card, serie_id, set_id, local_id), ok in zip(todo, found):
        if ok:
            card["image"] = f"{ASSETS}/{lang}/{serie_id}/{set_id}/{local_id}"
            added[card["id"]] = card["image"]
    for s in sets:
        for brief in s.get("cards", []):
            if not brief.get("image") and brief.get("id") in added:
                brief["image"] = added[brief["id"]]
    log(f"{lang}: added {len(added)} image(s) from the asset server (checked {len(todo)} cards without image)")
    return len(added)

# ---- CardTrader alternative images (ja only, after the asset-server step) ----
CT_API = "https://api.cardtrader.com/api/v2"
CT_SITE = "https://cardtrader.com"
CT_POKEMON_GAME_ID = 5  # fallback when GET /games does not list a Pokemon game
CT_MIN_INTERVAL = 0.06  # API limit is 200 requests / 10 s
DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
SEALED_RE = re.compile(r"\b(booster|box|deck|pack|bundle|blister|tin|case|collection|kit|display|set of|binder|"
                       r"sleeves?|playmat|promo pack|starter|theme deck|merchandise|accessor)", re.I)


def load_ja_set_names(path=None):
    """TCGdex ja set id -> English set name (data/ja_set_names.json, see PACKS.md for how to refresh it)."""
    with open(path or os.path.join(DATA_DIR, "ja_set_names.json"), encoding="utf-8") as f:
        return json.load(f)


def load_ja_species(path=None):
    """Japanese Pokemon name -> English name (data/ja_species.tsv: `ja<TAB>en` per line)."""
    out = {}
    with open(path or os.path.join(DATA_DIR, "ja_species.tsv"), encoding="utf-8") as f:
        for line in f:
            parts = line.rstrip("\n").split("\t")
            if len(parts) >= 2 and parts[0] and parts[1]:
                out[parts[0]] = parts[1]
    return out


class CardTraderClient:
    """Minimal CardTrader API client (Bearer token). `opener` and `sleep` are injectable."""

    def __init__(self, token, opener=urllib.request.urlopen, sleep=time.sleep, retries=5):
        self.token, self.opener, self.sleep, self.retries = token, opener, sleep, retries
        self._cache = {}  # the card-list step and the image step ask for the same expansions and blueprints

    def _get(self, path):
        last = None
        for attempt in range(self.retries):
            req = urllib.request.Request(CT_API + path, headers={
                "User-Agent": USER_AGENT, "Accept": "application/json", "Authorization": f"Bearer {self.token}"})
            try:
                with self.opener(req, timeout=60) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                self.sleep(CT_MIN_INTERVAL)
                return body
            except urllib.error.HTTPError as e:
                last = f"HTTP {e.code}"
                if e.code not in RETRY_STATUS:
                    raise BuildError(f"CardTrader {path}: {last}")
            except (urllib.error.URLError, TimeoutError, ConnectionError, json.JSONDecodeError) as e:
                last = repr(e)
            self.sleep(min(2 ** attempt, 30) * 0.5)
        raise BuildError(f"CardTrader {path}: giving up after {self.retries} attempts ({last})")

    def pokemon_expansions(self):
        if "expansions" not in self._cache:
            self._cache["expansions"] = self._pokemon_expansions()
        return self._cache["expansions"]

    def _pokemon_expansions(self):
        games = self._get("/games")
        games = games.get("array", games) if isinstance(games, dict) else games
        ids = {g["id"] for g in games if "pok" in (str(g.get("name", "")) + str(g.get("display_name", ""))).lower()}
        ids = ids or {CT_POKEMON_GAME_ID}
        return [e for e in self._get("/expansions") if e.get("game_id") in ids]

    def blueprints(self, expansion_id):
        key = ("blueprints", int(expansion_id))
        if key not in self._cache:
            self._cache[key] = self._get(f"/blueprints/export?expansion_id={int(expansion_id)}")
        return self._cache[key]


def make_cardtrader_client(env=None):
    token = (os.environ if env is None else env).get("CARDTRADER_TOKEN")
    return CardTraderClient(token) if token else None


def norm_set_name(name):
    """Lowercase, accents and the words "jp"/"japanese" removed, only letters and digits kept."""
    s = unicodedata.normalize("NFKD", name or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    s = re.sub(r"\b(jp|japanese)\b", " ", s)
    return re.sub(r"[^a-z0-9]", "", s)


def number_part(raw):
    """Numeric part of a collector number or localId ("015/062 (c)" -> 15), None when there is no digit."""
    m = re.search(r"\d+", str(raw or ""))
    return int(m.group()) if m else None


def blueprint_image(bp):
    img = (bp.get("image") or {}).get("url")
    if img:
        return img if img.startswith("http") else CT_SITE + img
    return bp.get("image_url") or None


def blueprint_number(bp):
    return (bp.get("fixed_properties") or {}).get("collector_number")


def is_sealed(bp):
    return not blueprint_number(bp) and bool(SEALED_RE.search(bp.get("name") or ""))


# TCGdex set id -> CardTrader expansion code for old sets whose code/name do not match (checked first)
CT_SET_ALIASES = {
    "PMCG1": "1ep", "PMCG2": "jun", "PMCG3": "myf", "PMCG4": "rog", "PMCG5": "gls", "PMCG6": "gcd",
    "neo1": "gstnw", "neo2": "ctr", "neo3": "awl", "neo4": "del", "VS1": "pvs", "web1": "pwe", "SM1p": "sm1plus",
    "ADV1": "exp", "ADV5": "uns", "CP6": "ep20", "XY11a": "xy11f", "XY11b": "xy11",
}
LV_RE = re.compile(r"\s+Lv\.?\s*\d+.*$", re.I)
# Japanese owner prefix ("XのY") -> English owner as CardTrader writes it ("X's Y")
CT_OWNERS = {
    "タケシ": "Brock", "カスミ": "Misty", "マチス": "Lt. Surge", "エリカ": "Erika", "ナツメ": "Sabrina",
    "キョウ": "Koga", "カツラ": "Blaine", "サカキ": "Giovanni", "ロケット団": "Rocket", "R団": "Rocket",
    "ハヤト": "Falkner", "ツクシ": "Bugsy", "アカネ": "Whitney", "マツバ": "Morty", "シジマ": "Chuck",
    "ミカン": "Jasmine", "ヤナギ": "Pryce", "イブキ": "Clair", "アンズ": "Janine",
}
CT_PREFIXES = {"わるい": "Dark", "ひかる": "Shining", "ライト": "Light"}


def match_expansion(set_doc, expansions, set_names):
    """The CardTrader expansion of a TCGdex set: explicit alias table, else code == lowercased set id, else normalized
    English name. Must be unique."""
    alias = CT_SET_ALIASES.get(set_doc.get("id"))
    if alias:
        hits = [e for e in expansions if (e.get("code") or "").lower() == alias]
        if len(hits) == 1:
            return hits[0]
    sid = (set_doc.get("id") or "").lower()
    by_code = [e for e in expansions if sid and (e.get("code") or "").lower() == sid]
    if len(by_code) == 1:
        return by_code[0]
    if by_code:
        return None
    english = norm_set_name(set_names.get(set_doc.get("id"), ""))
    if not english:
        return None
    by_name = [e for e in expansions if norm_set_name(e.get("name")) == english]
    return by_name[0] if len(by_name) == 1 else None


def english_species(ja_name, species):
    if ja_name in species:
        return species[ja_name]
    best = max((k for k in species if ja_name and ja_name.startswith(k)), key=len, default=None)
    return species[best] if best else None


def strip_level(name):
    """CardTrader level suffix removed: "Brock's Zubat Lv.11" -> "Brock's Zubat"."""
    return LV_RE.sub("", name or "").strip()


def english_card_name(ja_name, species):
    """(English name, plain) for a Japanese card name: species table plus the safe prefixes ("わるい" Dark, "ひかる"
    Shining, "ライト" Light) and owners ("XのY" -> "X's Y"). `plain` is True for a bare species name. None if unknown."""
    if not ja_name:
        return None
    if ja_name in species:
        return species[ja_name], True
    for pre, en_pre in CT_PREFIXES.items():
        if ja_name.startswith(pre) and ja_name[len(pre):] in species:
            return f"{en_pre} {species[ja_name[len(pre):]]}", False
    for owner, en_owner in CT_OWNERS.items():
        if ja_name.startswith(owner + "の") and ja_name[len(owner) + 1:] in species:
            return f"{en_owner}'s {species[ja_name[len(owner) + 1:]]}", False
    en = english_species(ja_name, species)
    return (en, True) if en else None


def unique_by_name(en, blueprints, allow_prefix=True):
    """The only blueprint whose name (level suffix stripped) equals `en`, case-insensitive; else (plain names only)
    the only one whose name starts with it; else None."""
    en = en.lower()
    exact = [b for b in blueprints if strip_level(b.get("name")).lower() == en]
    if exact:
        return exact[0] if len(exact) == 1 else None
    if not allow_prefix:
        return None
    pre = [b for b in blueprints if re.match(re.escape(en) + r"\b", strip_level(b.get("name")).lower())]
    return pre[0] if len(pre) == 1 else None


def match_blueprint(card, blueprints, species):
    cards_bps = [b for b in blueprints if not is_sealed(b)]
    numbered = [b for b in cards_bps if blueprint_number(b)]
    if numbered and len(numbered) * 2 >= len(cards_bps):  # a few stray numbers in an old set do not make it numbered
        n = number_part(card.get("localId"))
        if n is None:
            return None
        hits = [b for b in numbered if number_part(blueprint_number(b)) == n]
        if not hits:
            return None
        # several printings share a number (variants like "009/165R-g"): prefer the plain one, else the first
        hits.sort(key=lambda b: len(re.sub(r"[\d/\s]", "", blueprint_number(b))))
        return hits[0]
    found = english_card_name(card.get("name") or "", species)
    return unique_by_name(found[0], cards_bps, allow_prefix=found[1]) if found else None


def add_cardtrader_images(lang, sets, cards, client, set_names=None, species=None, log=print):
    """For cards still without `image`, looks the card up on CardTrader and sets `altImage` (full URL) and
    `altImageSource` ("cardtrader") on the card and on its entry in the set's card list. Never raises: a missing
    token (client None) or any CardTrader failure is logged and the build goes on. Returns the count added."""
    if client is None:
        log(f"{lang}: CARDTRADER_TOKEN not set, skipping CardTrader alternative images")
        return 0
    try:
        set_names = load_ja_set_names() if set_names is None else set_names
        species = load_ja_species() if species is None else species
        set_by_id = {s["id"]: s for s in sets}
        pending = {}
        for card in cards:
            if not card.get("image") and not card.get("altImage"):
                pending.setdefault((card.get("set") or {}).get("id"), []).append(card)
        expansions = client.pokemon_expansions()
        added, sets_matched = {}, 0
        for set_id, set_cards in sorted(pending.items(), key=lambda kv: str(kv[0])):
            set_doc = set_by_id.get(set_id)
            exp = match_expansion(set_doc, expansions, set_names) if set_doc else None
            if not exp:
                continue
            sets_matched += 1
            blueprints = client.blueprints(exp["id"])
            for card in set_cards:
                bp = match_blueprint(card, blueprints, species)
                url = blueprint_image(bp) if bp else None
                if url:
                    added[card["id"]] = url
        for card in cards:
            if card.get("id") in added:
                card["altImage"], card["altImageSource"] = added[card["id"]], "cardtrader"
        for s in sets:
            for brief in s.get("cards", []):
                if not brief.get("image") and brief.get("id") in added:
                    brief["altImage"], brief["altImageSource"] = added[brief["id"]], "cardtrader"
        n_pending = sum(len(v) for v in pending.values())
        log(f"{lang}: added {len(added)} CardTrader image(s) ({n_pending} cards without image, "
            f"{sets_matched}/{len(pending)} sets matched)")
        return len(added)
    except Exception as e:  # never fail the build because of an optional source
        log(f"{lang}: CardTrader step failed, continuing without alternative images: {e!r}")
        return 0


# ---- CardTrader card lists (ja only, first step): sets that TCGdex lists without any card ----
# TCGdex knows about 80 Japanese sets (ADV, LEGEND, BW, XY, early S: HeartGold Collection, Shiny Star V...) only by
# name and count, with an empty card list, so the app hides them. Their card list is rebuilt from CardTrader.
CT_LIST_SKIP_PREFIXES = ("CS",)  # Chinese sets filed under ja on TCGdex: not Japanese cards
CT_LIST_MIN_SHARE = 0.8  # share of the official count the CardTrader expansion must cover to be trusted
DENOM_RE = re.compile(r"\d+\s*[a-z]?\s*/\s*0*(\d+)", re.I)
CT_NAME_SUFFIXES = {"ex", "EX", "GX", "V", "VMAX", "VSTAR", "V-UNION", "LV.X", "LEGEND", "BREAK", "Prime", "G", "GL",
                    "FB", "C", "4", "E", "δ", "TAG", "TEAM"}
CT_NAME_PREFIXES = {"Alolan": "アローラ", "Galarian": "ガラル", "Hisuian": "ヒスイ", "Paldean": "パルデア", "Mega": "M",
                    "M": "M", "Primal": "ゲンシ", "Team Rocket's": "ロケット団の", "Rocket's": "ロケット団の"}


def blueprint_denominator(bp):
    """Printed set total of a blueprint ("039/070" -> 70), from its collector number or version; None if absent."""
    for raw in (blueprint_number(bp), bp.get("version")):
        m = DENOM_RE.search(str(raw or ""))
        if m:
            return int(m.group(1))
    return None


def list_blueprints(blueprints, total):
    """Number -> blueprint for the cards of a set printed as "n/total" (secret cards past the total included);
    numbered blueprints without a printed total are kept too. Several printings of one number (mirror, "011h"...):
    the plainest collector number wins, then one with the printed total."""
    by_number = {}
    for b in blueprints:
        denom = blueprint_denominator(b)
        if is_sealed(b) or not blueprint_number(b) or denom not in (None, total):
            continue
        n = number_part(blueprint_number(b))
        if n is None or n <= 0:
            continue
        by_number.setdefault(n, []).append(b)
    return {n: sorted(hits, key=lambda b: (len(re.sub(r"[\d/\s]", "", blueprint_number(b))),
                                           blueprint_denominator(b) is None))[0]
            for n, hits in by_number.items()}


def covers(chosen, total):
    """True when the chosen blueprints cover CT_LIST_MIN_SHARE of the set and enough of them print "n/total"."""
    within = sum(1 for n in chosen if n <= total)
    explicit = sum(1 for b in chosen.values() if blueprint_denominator(b) == total)
    return within >= total * CT_LIST_MIN_SHARE and explicit >= max(3, len(chosen) * 0.3)


def list_expansion(set_doc, expansions, set_names, client):
    """(expansion, number -> blueprint, printed total) for a set without cards, or None. Candidates in order: same
    English name, alias table, same code; the first whose blueprints cover the official count printed "n/official"
    wins (CardTrader codes do not always follow TCGdex ids: "bw1b" is Black Collection, TCGdex BW1a). TCGdex has a
    wrong official count for a few sets (Reviving Legends: 70, printed /080): a candidate found by name or alias may
    then use its own printed total instead; a candidate found only by code may not."""
    official = (set_doc.get("cardCount") or {}).get("official") or 0
    if official <= 0:
        return None
    english = norm_set_name(set_names.get(set_doc.get("id"), ""))
    alias = CT_SET_ALIASES.get(set_doc.get("id"), "")
    sid = (set_doc.get("id") or "").lower()
    candidates = [(e, True) for e in expansions if english and norm_set_name(e.get("name")) == english]
    candidates += [(e, True) for e in expansions if alias and (e.get("code") or "").lower() == alias]
    candidates += [(e, False) for e in expansions if sid and (e.get("code") or "").lower() == sid]
    seen, fallback = set(), None
    for exp, trusted in candidates:
        if exp.get("id") in seen:
            continue
        seen.add(exp.get("id"))
        blueprints = client.blueprints(exp["id"])
        chosen = list_blueprints(blueprints, official)
        if covers(chosen, official):
            return exp, chosen, official
        if trusted and fallback is None:
            denoms = [d for d in (blueprint_denominator(b) for b in blueprints if not is_sealed(b)) if d]
            printed = max(set(denoms), key=denoms.count) if denoms else None
            if printed and printed != official:
                chosen = list_blueprints(blueprints, printed)
                if covers(chosen, printed):
                    fallback = (exp, chosen, printed)
    return fallback


def japanese_card_name(en_name, species_en_ja):
    """Japanese name for a CardTrader (English) card name when it is a species, with a safe prefix (region, Mega,
    Team Rocket's) and Latin suffixes ("ex", "LEGEND", "LV.X"...), written as TCGdex does ("ホウオウLEGEND");
    any other name (Trainers, Energies, unknown words) stays in English."""
    name = (en_name or "").strip()
    if name in species_en_ja:
        return species_en_ja[name]
    prefix = ""
    for en_pre, ja_pre in sorted(CT_NAME_PREFIXES.items(), key=lambda kv: -len(kv[0])):
        if name.startswith(en_pre + " "):
            prefix, rest = ja_pre, name[len(en_pre) + 1:]
            break
    else:
        rest = name
    for en in sorted((k for k in species_en_ja if rest == k or rest.startswith(k + " ")), key=len, reverse=True):
        tail = rest[len(en):].split()
        tail = ["LEGEND" if t.lower() == "legend" else t for t in tail]
        if all(t in CT_NAME_SUFFIXES for t in tail):
            return prefix + species_en_ja[en] + "".join(tail)
        break
    return name


def add_cardtrader_card_lists(lang, sets, cards, client, set_names=None, species=None, log=print):
    """For sets that TCGdex lists with an empty card list, builds the list from the matching CardTrader expansion:
    one card per collector number (id "{set}-{nnn}", localId zero-padded to 3 digits, name in Japanese when it is a
    species, `altImage`/`altImageSource` from CardTrader, `dataSource` = "cardtrader"), appended to `cards` and to the
    set's `cards`. Never raises (missing token or CardTrader down: logged, the sets stay empty). Returns sets filled."""
    if client is None:
        log(f"{lang}: CARDTRADER_TOKEN not set, skipping CardTrader card lists")
        return 0
    try:
        set_names = load_ja_set_names() if set_names is None else set_names
        species = load_ja_species() if species is None else species
        species_en_ja = {}
        for ja, en in species.items():
            species_en_ja.setdefault(en, ja)
        empty = [s for s in sets if not s.get("cards") and not str(s.get("id", "")).startswith(CT_LIST_SKIP_PREFIXES)]
        if not empty:
            return 0
        expansions = client.pokemon_expansions()
        filled, missed, added = [], [], 0
        for set_doc in empty:
            found = list_expansion(set_doc, expansions, set_names, client)
            if not found:
                missed.append(set_doc["id"])
                continue
            exp, chosen, printed = found
            if printed != (set_doc.get("cardCount") or {}).get("official"):
                count = set_doc.setdefault("cardCount", {})
                count["official"] = printed
                count["total"] = max(count.get("total") or 0, printed)
            ref = {k: set_doc[k] for k in ("id", "name") if k in set_doc}
            briefs = []
            for n in sorted(chosen):
                b = chosen[n]
                local_id = f"{n:03d}"
                card = {"id": f"{set_doc['id']}-{local_id}", "localId": local_id,
                        "name": japanese_card_name(b.get("name"), species_en_ja), "set": dict(ref),
                        "dataSource": "cardtrader"}
                url = blueprint_image(b)
                if url:
                    card["altImage"], card["altImageSource"] = url, "cardtrader"
                cards.append(card)
                briefs.append({k: card[k] for k in ("id", "localId", "name", "altImage", "altImageSource") if k in card})
            set_doc["cards"] = briefs
            set_doc["cardsSource"] = "cardtrader"
            count = set_doc.setdefault("cardCount", {})
            count["total"] = max(count.get("total") or 0, len(briefs))
            filled.append(f"{set_doc['id']}={exp.get('code')}")
            added += len(briefs)
        cards.sort(key=lambda c: c["id"])
        log(f"{lang}: CardTrader card lists for {len(filled)}/{len(empty)} empty sets ({added} cards): "
            f"{', '.join(filled)}; still empty: {', '.join(missed) or '-'}")
        return len(filled)
    except Exception as e:  # never fail the build because of an optional source
        log(f"{lang}: CardTrader card-list step failed, continuing without: {e!r}")
        return 0


# ---- Limitless TCG alternative images (ja only, after the CardTrader step) ----
LIMITLESS_CDN = "https://limitlesstcg.nyc3.cdn.digitaloceanspaces.com/tpc"
LIMITLESS_CODES = {"SV-P": "SVP", "M-P": "MP"}  # TCGdex set id -> Limitless set code (else the same id)
LIMITLESS_SKIP_SERIES = {"PMCG", "neo", "VS", "web", "e", "PCG"}  # series Limitless has no pages for
LIMITLESS_CONCURRENCY = 8


def limitless_url(card, serie_id):
    """Candidate Limitless image URL of a card, None for series Limitless does not cover or without a number."""
    set_id = (card.get("set") or {}).get("id")
    n = number_part(card.get("localId"))
    if not set_id or n is None or serie_id in LIMITLESS_SKIP_SERIES:
        return None
    code = LIMITLESS_CODES.get(set_id, set_id)
    return f"{LIMITLESS_CDN}/{urllib.parse.quote(code)}/{urllib.parse.quote(code)}_{n}_R_JP.png"


def add_limitless_images(lang, sets, cards, head=http_head_status, concurrency=LIMITLESS_CONCURRENCY, log=print):
    """For cards still without `image` and `altImage`, HEADs the predictable Limitless URL and on 200 sets `altImage`
    and `altImageSource` ("limitless") on the card and in the set's card list. A failed check counts as missing."""
    serie_by_set = {s["id"]: (s.get("serie") or {}).get("id") for s in sets}
    todo = []
    for card in cards:
        if card.get("image") or card.get("altImage"):
            continue
        url = limitless_url(card, serie_by_set.get((card.get("set") or {}).get("id")))
        if url:
            todo.append((card, url))

    def check(item):
        try:
            return head(item[1]) == 200
        except Exception:
            return False

    with concurrent.futures.ThreadPoolExecutor(concurrency) as pool:
        found = list(pool.map(check, todo))
    added = {c["id"]: u for (c, u), ok in zip(todo, found) if ok}
    for card in cards:
        if card.get("id") in added:
            card["altImage"], card["altImageSource"] = added[card["id"]], "limitless"
    for s in sets:
        for brief in s.get("cards", []):
            if not brief.get("image") and not brief.get("altImage") and brief.get("id") in added:
                brief["altImage"], brief["altImageSource"] = added[brief["id"]], "limitless"
    log(f"{lang}: added {len(added)} Limitless image(s) (checked {len(todo)} cards without image)")
    return len(added)


def load_languages(path):
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    codes = []
    for entry in doc.get("languages", []):
        code = entry.get("code") if isinstance(entry, dict) else None
        if not isinstance(code, str) or not LANG_RE.match(code):
            raise BuildError(f"invalid language entry: {entry!r}")
        if code in codes:
            raise BuildError(f"duplicate language: {code}")
        codes.append(code)
    if not codes:
        raise BuildError("languages.json lists no languages")
    return codes


def path_id(raw):
    """URL path segment for a TCGdex id: ids like "SM1+" or "exu-?" must be percent-encoded ("+" alone is a 404).
    "%" stays as is, because some ids already come encoded (e.g. "exu-%3F")."""
    return urllib.parse.quote(raw, safe="%")


def clean_card(card):
    return {k: v for k, v in card.items() if k not in DROP_CARD_FIELDS}


def brief_card(brief, set_doc):
    """Card built from the set's card list when its detail endpoint is missing."""
    card = clean_card(dict(brief))
    card["set"] = {k: set_doc[k] for k in ("id", "name") if k in set_doc}
    return card


def canonical(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def fetch_pack_content(lang, get=http_get_json, only_set=None, concurrency=CONCURRENCY, log=print,
                       head=http_head_status, cardtrader=None, limitless_head=None):
    """Returns the pack content dict: sets (full set documents, card lists inside) and cards (full details)."""
    set_list = get(f"{API}/{lang}/sets")
    ids = sorted(s["id"] for s in set_list)
    if only_set:
        ids = [i for i in ids if i == only_set]
    if not ids:
        raise BuildError(f"{lang}: no sets")
    with concurrent.futures.ThreadPoolExecutor(concurrency) as pool:
        sets = list(pool.map(lambda i: get(f"{API}/{lang}/sets/{path_id(i)}"), ids))
        briefs = {}
        for s in sets:
            for c in s.get("cards", []):
                briefs.setdefault(c["id"], (c, s))
        card_ids = sorted(briefs)
        log(f"{lang}: {len(sets)} sets, {len(card_ids)} cards")
        missing = []

        def fetch_card(card_id):
            try:
                return clean_card(get(f"{API}/{lang}/cards/{path_id(card_id)}"))
            except NotFound:
                missing.append(card_id)
                return brief_card(*briefs[card_id])

        cards = list(pool.map(fetch_card, card_ids))
    if missing:
        log(f"{lang}: {len(missing)} card(s) without details, kept with set-list data: {', '.join(sorted(missing))}")
        allowed = max(MIN_MISSING_ALLOWED, int(len(card_ids) * MAX_MISSING_SHARE))
        if len(missing) > allowed:
            raise BuildError(f"{lang}: {len(missing)} cards missing details (max {allowed})")
    if lang in IMAGE_LANGS:
        ct = cardtrader or make_cardtrader_client()
        add_cardtrader_card_lists(lang, sets, cards, ct, log=log)
        add_missing_images(lang, sets, cards, head=head, log=log)
        add_cardtrader_images(lang, sets, cards, ct, log=log)
        add_limitless_images(lang, sets, cards, head=limitless_head or head, log=log)
        cards.sort(key=lambda c: c["id"])
    return {"schemaVersion": SCHEMA_VERSION, "lang": lang, "sets": sets, "cards": cards}


def build_pack(content, date):
    """Returns (gz_bytes, index_entry). The gzip is deterministic (mtime 0) for a given content."""
    raw = canonical(content)
    gz = gzip.compress(raw, 9, mtime=0)
    lang = content["lang"]
    entry = {
        "lang": lang,
        "file": f"{lang}.json.gz",
        "schemaVersion": SCHEMA_VERSION,
        "version": date,
        "date": date,
        "contentHash": hashlib.sha256(raw).hexdigest(),
        "sha256": hashlib.sha256(gz).hexdigest(),
        "size": len(gz),
        "uncompressedSize": len(raw),
        "setCount": len(content["sets"]),
        "cardCount": len(content["cards"]),
    }
    return gz, entry


def check_not_shrunk(entry, prev):
    if prev and entry["cardCount"] < prev.get("cardCount", 0) * 0.5:
        raise BuildError(f"{entry['lang']}: card count dropped from {prev['cardCount']} to {entry['cardCount']}, refusing")


def run(codes, out, previous, date, fetch, log=print):
    """Core logic, network-free given `fetch(lang) -> content`. Returns the index."""
    os.makedirs(out, exist_ok=True)
    prev_by_lang = {e["lang"]: e for e in (previous or {}).get("packs", [])}
    packs, changed = [], []
    for lang in codes:
        content = fetch(lang)
        gz, entry = build_pack(content, date)
        prev = prev_by_lang.get(lang)
        if prev and prev.get("contentHash") == entry["contentHash"] and prev.get("schemaVersion") == SCHEMA_VERSION:
            log(f"{lang}: unchanged ({prev['version']})")
            packs.append(prev)
            continue
        check_not_shrunk(entry, prev)
        with open(os.path.join(out, entry["file"]), "wb") as f:
            f.write(gz)
        log(f"{lang}: changed -> version {date}, {entry['size']} bytes")
        packs.append(entry)
        changed.append(lang)
    removed = sorted(set(prev_by_lang) - set(codes))
    index = {"schemaVersion": SCHEMA_VERSION, "generated": date, "packs": packs}
    with open(os.path.join(out, "index.json"), "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, indent=2)
        f.write("\n")
    with open(os.path.join(out, "changed.txt"), "w") as f:
        f.write("".join(f"{c}\n" for c in changed))
    with open(os.path.join(out, "removed.txt"), "w") as f:
        f.write("".join(f"{c}\n" for c in removed))
    return index


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--languages", default="languages.json")
    ap.add_argument("--out", default="dist")
    ap.add_argument("--previous")
    ap.add_argument("--only-set", help="debug: restrict to one set id (never publish the result)")
    ap.add_argument("--date", default=datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d"))
    args = ap.parse_args(argv)
    previous = None
    if args.previous and os.path.exists(args.previous):
        with open(args.previous, encoding="utf-8") as f:
            previous = json.load(f)
    try:
        codes = load_languages(args.languages)
        run(codes, args.out, previous, args.date, lambda lang: fetch_pack_content(lang, only_set=args.only_set))
    except BuildError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
