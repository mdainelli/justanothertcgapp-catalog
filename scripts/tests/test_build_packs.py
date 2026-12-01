import gzip
import io
import json
import urllib.error

import pytest

import build_packs as bp


def fake_get(db):
    def get(url):
        return db[url]
    return get


def make_db(lang="en"):
    base = f"{bp.API}/{lang}"
    return {
        f"{base}/sets": [{"id": "b1", "name": "B"}, {"id": "a1", "name": "A"}],
        f"{base}/sets/a1": {"id": "a1", "name": "A", "cards": [{"id": "a1-1", "localId": "1"}, {"id": "a1-2", "localId": "2"}]},
        f"{base}/sets/b1": {"id": "b1", "name": "B", "cards": [{"id": "b1-1", "localId": "1"}, {"id": "a1-2", "localId": "2"}]},
        f"{base}/cards/a1-1": {"id": "a1-1", "name": "X", "hp": 60, "pricing": {"cardmarket": {}}, "updated": "t", "variants": {"normal": True}},
        f"{base}/cards/a1-2": {"id": "a1-2", "name": "Y"},
        f"{base}/cards/b1-1": {"id": "b1-1", "name": "Z", "dexId": [1]},
    }


def test_fetch_content_sorted_dedup_and_clean():
    c = bp.fetch_pack_content("en", get=fake_get(make_db()), log=lambda *_: None)
    assert [s["id"] for s in c["sets"]] == ["a1", "b1"]
    assert [x["id"] for x in c["cards"]] == ["a1-1", "a1-2", "b1-1"]
    assert "pricing" not in c["cards"][0] and "updated" not in c["cards"][0]
    assert c["cards"][0]["variants"] == {"normal": True} and c["cards"][0]["hp"] == 60
    assert c["cards"][2]["dexId"] == [1]
    assert c["schemaVersion"] == 1 and c["lang"] == "en"


def test_only_set():
    c = bp.fetch_pack_content("en", get=fake_get(make_db()), only_set="a1", log=lambda *_: None)
    assert len(c["sets"]) == 1 and len(c["cards"]) == 2


def test_pack_is_deterministic_and_entry_correct():
    c = bp.fetch_pack_content("en", get=fake_get(make_db()), log=lambda *_: None)
    gz1, e1 = bp.build_pack(c, "2026-01-01")
    gz2, e2 = bp.build_pack(c, "2026-02-02")
    assert gz1 == gz2 and e1["sha256"] == e2["sha256"] and e1["contentHash"] == e2["contentHash"]
    assert json.loads(gzip.decompress(gz1))["lang"] == "en"
    assert (e1["setCount"], e1["cardCount"], e1["size"]) == (2, 3, len(gz1))
    assert e1["file"] == "en.json.gz" and e1["version"] == "2026-01-01"


def run_build(tmp_path, codes, previous, date, dbs):
    out = tmp_path / "out"
    idx = bp.run(codes, str(out), previous, date,
                 lambda lang: bp.fetch_pack_content(lang, get=fake_get(dbs[lang]), log=lambda *_: None),
                 log=lambda *_: None)
    return out, idx


def test_only_changed_languages_republished(tmp_path):
    dbs = {"en": make_db("en"), "it": make_db("it")}
    out1, idx1 = run_build(tmp_path, ["en", "it"], None, "2026-01-01", dbs)
    assert (out1 / "changed.txt").read_text() == "en\nit\n"
    assert (out1 / "en.json.gz").exists()
    dbs["it"][f"{bp.API}/it/cards/a1-2"]["name"] = "Changed"
    out2, idx2 = run_build(tmp_path / "second", ["en", "it"], idx1, "2026-01-08", dbs)
    assert (out2 / "changed.txt").read_text() == "it\n"
    assert not (out2 / "en.json.gz").exists()
    by = {p["lang"]: p for p in idx2["packs"]}
    assert by["en"]["version"] == "2026-01-01" and by["it"]["version"] == "2026-01-08"
    assert json.loads((out2 / "index.json").read_text())["packs"] == idx2["packs"]


def test_removed_and_added_language(tmp_path):
    dbs = {"en": make_db("en"), "it": make_db("it"), "ja": make_db("ja")}
    _, idx1 = run_build(tmp_path, ["en", "it"], None, "2026-01-01", dbs)
    out2, idx2 = run_build(tmp_path / "s", ["en", "ja"], idx1, "2026-01-08", dbs)
    assert (out2 / "changed.txt").read_text() == "ja\n"
    assert (out2 / "removed.txt").read_text() == "it\n"
    assert [p["lang"] for p in idx2["packs"]] == ["en", "ja"]


def test_shrink_guard(tmp_path):
    dbs = {"en": make_db("en")}
    prev = {"packs": [{"lang": "en", "cardCount": 100, "contentHash": "x", "version": "v"}]}
    with pytest.raises(bp.BuildError):
        run_build(tmp_path, ["en"], prev, "2026-01-08", dbs)


def test_load_languages(tmp_path):
    p = tmp_path / "l.json"
    p.write_text('{"languages":[{"code":"en"},{"code":"zh-tw"}]}')
    assert bp.load_languages(str(p)) == ["en", "zh-tw"]
    for bad in ('{"languages":[]}', '{"languages":[{"code":"E N"}]}', '{"languages":[{"code":"en"},{"code":"en"}]}'):
        p.write_text(bad)
        with pytest.raises(bp.BuildError):
            bp.load_languages(str(p))


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


def test_retries_503_then_succeeds():
    calls = []

    def opener(req, timeout):
        calls.append(req.get_header("User-agent"))
        if len(calls) < 3:
            raise urllib.error.HTTPError(req.full_url, 503, "x", {}, None)
        return Resp(b'{"ok":true}')

    assert bp.http_get_json("http://x", sleep=lambda s: None, opener=opener) == {"ok": True}
    assert len(calls) == 3 and calls[0].startswith("justanothertcgapp")


def missing_get(db, missing):
    def get(url):
        if url in missing:
            raise bp.NotFound(url)
        return db[url]
    return get


def test_card_without_details_kept_from_set_list():
    db = make_db()
    url = f"{bp.API}/en/cards/a1-2"
    c = bp.fetch_pack_content("en", get=missing_get(db, {url}), log=lambda *_: None)
    card = next(x for x in c["cards"] if x["id"] == "a1-2")
    assert card["localId"] == "2" and card["set"]["id"] == "a1"


def test_too_many_cards_without_details_fail(monkeypatch):
    monkeypatch.setattr(bp, "MIN_MISSING_ALLOWED", 1)
    db = make_db()
    missing = {f"{bp.API}/en/cards/a1-1", f"{bp.API}/en/cards/a1-2"}
    with pytest.raises(bp.BuildError):
        bp.fetch_pack_content("en", get=missing_get(db, missing), log=lambda *_: None)


def test_missing_set_still_fails():
    db = make_db()
    with pytest.raises(bp.NotFound):
        bp.fetch_pack_content("en", get=missing_get(db, {f"{bp.API}/en/sets/a1"}), log=lambda *_: None)


def test_404_fails_fast_and_exhausted_retries_fail():
    def nf(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 404, "x", {}, None)

    with pytest.raises(bp.NotFound):
        bp.http_get_json("http://x", sleep=lambda s: None, opener=nf)

    n = []

    def always503(req, timeout):
        n.append(1)
        raise urllib.error.HTTPError(req.full_url, 503, "x", {}, None)

    with pytest.raises(bp.BuildError):
        bp.http_get_json("http://x", retries=3, sleep=lambda s: None, opener=always503)
    assert len(n) == 3


def test_path_id_encodes_special_ids():
    assert bp.path_id("SM1+") == "SM1%2B"
    assert bp.path_id("exu-?") == "exu-%3F"
    assert bp.path_id("exu-%3F") == "exu-%3F"
    assert bp.path_id("swsh3-136") == "swsh3-136"


def make_ja_db():
    base = f"{bp.API}/ja"
    return {
        f"{base}/sets": [{"id": "SM1+"}],
        f"{base}/sets/SM1%2B": {"id": "SM1+", "serie": {"id": "SM"}, "cards": [
            {"id": "SM1+-1", "localId": "001"}, {"id": "SM1+-2", "localId": "002"}, {"id": "SM1+-3", "localId": "003", "image": "keep"}]},
        f"{base}/cards/SM1%2B-1": {"id": "SM1+-1", "localId": "001", "set": {"id": "SM1+"}},
        f"{base}/cards/SM1%2B-2": {"id": "SM1+-2", "localId": "002", "set": {"id": "SM1+"}},
        f"{base}/cards/SM1%2B-3": {"id": "SM1+-3", "localId": "003", "image": "keep", "set": {"id": "SM1+"}},
    }


def test_ja_images_added_from_asset_server():
    seen = []

    def head(url):
        seen.append(url)
        return 200 if "/001/" in url else 404

    c = bp.fetch_pack_content("ja", get=fake_get(make_ja_db()), head=head, limitless_head=lambda url: 404,
                              log=lambda *_: None)
    assert sorted(seen) == [f"{bp.ASSETS}/ja/SM/SM1%2B/001/low.webp", f"{bp.ASSETS}/ja/SM/SM1%2B/002/low.webp"]
    by = {x["id"]: x for x in c["cards"]}
    assert by["SM1+-1"]["image"] == f"{bp.ASSETS}/ja/SM/SM1+/001"
    assert "image" not in by["SM1+-2"] and by["SM1+-3"]["image"] == "keep"
    brief = {x["id"]: x for x in c["sets"][0]["cards"]}
    assert brief["SM1+-1"]["image"] == by["SM1+-1"]["image"] and "image" not in brief["SM1+-2"]


def test_images_not_checked_for_other_languages():
    def head(url):
        raise AssertionError("no network for non-ja")

    bp.fetch_pack_content("en", get=fake_get(make_db()), head=head, log=lambda *_: None)


def test_head_status_retries_and_404():
    calls = []

    def opener(req, timeout):
        calls.append(req.get_method())
        if len(calls) == 1:
            raise urllib.error.HTTPError(req.full_url, 429, "x", {}, None)
        if len(calls) == 2:
            raise urllib.error.URLError("boom")
        r = Resp(b"")
        r.status = 200
        return r

    assert bp.http_head_status("http://x", sleep=lambda s: None, opener=opener) == 200
    assert calls == ["HEAD"] * 3

    def nf(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 404, "x", {}, None)

    assert bp.http_head_status("http://x", sleep=lambda s: None, opener=nf) == 404


# ---- CardTrader alternative images ----

class FakeCT:
    def __init__(self, expansions, blueprints, fail=False):
        self._e, self._b, self.fail, self.calls = expansions, blueprints, fail, []

    def pokemon_expansions(self):
        if self.fail:
            raise bp.BuildError("down")
        return self._e

    def blueprints(self, expansion_id):
        self.calls.append(expansion_id)
        return self._b[expansion_id]


def ct_bp(name, number=None, rel=None, preview=None):
    d = {"name": name, "fixed_properties": {"collector_number": number} if number else {},
         "image_url": preview or f"https://cardtrader.com/uploads/p/preview_{name}.jpg"}
    if rel:
        d["image"] = {"url": rel}
    return d


def ja_sets_cards(set_id, set_name, locals_names):
    cards = [{"id": f"{set_id}-{lid}", "localId": lid, "name": n, "set": {"id": set_id, "name": set_name}}
             for lid, n in locals_names]
    sets = [{"id": set_id, "name": set_name, "cards": [{"id": c["id"], "localId": c["localId"], "name": c["name"]}
                                                       for c in cards]}]
    return sets, cards


def run_ct(sets, cards, client, names=None, species=None):
    logs = []
    n = bp.add_cardtrader_images("ja", sets, cards, client, names or {}, species or {}, log=logs.append)
    return n, logs


def test_ct_code_and_number_match_prefers_full_size():
    sets, cards = ja_sets_cards("SV1S", "X", [("001", "A"), ("002", "B")])
    cards[1]["image"] = "https://assets.tcgdex.net/ja/sv/SV1S/002"
    ct = FakeCT([{"id": 7, "code": "sv1s", "name": "Whatever"}],
                {7: [ct_bp("Sprigatito", "001/078", rel="/uploads/full/sprig.jpg"), ct_bp("Other", "002/078")]})
    n, _ = run_ct(sets, cards, ct)
    assert n == 1
    assert cards[0]["altImage"] == "https://cardtrader.com/uploads/full/sprig.jpg"
    assert cards[0]["altImageSource"] == "cardtrader"
    assert "altImage" not in cards[1]
    brief = sets[0]["cards"][0]
    assert brief["altImage"] == cards[0]["altImage"] and brief["altImageSource"] == "cardtrader"
    assert "altImage" not in sets[0]["cards"][1]


def test_ct_name_match_and_preview_fallback():
    sets, cards = ja_sets_cards("PCG1", "x", [("010", "A")])
    ct = FakeCT([{"id": 1, "code": "zz", "name": "Other"}, {"id": 2, "code": "yy", "name": "Flight of Legends (Japanese)"}],
                {2: [ct_bp("Card", "10/80", preview="https://cardtrader.com/uploads/p/preview_a.jpg")]})
    n, _ = run_ct(sets, cards, ct, names={"PCG1": "Flight of Legends"})
    assert n == 1 and ct.calls == [2]
    assert cards[0]["altImage"] == "https://cardtrader.com/uploads/p/preview_a.jpg"


def test_ct_number_mismatch_no_match():
    sets, cards = ja_sets_cards("sv1", "x", [("005", "A")])
    ct = FakeCT([{"id": 1, "code": "SV1", "name": "n"}], {1: [ct_bp("A", "006/078"), ct_bp("B", "050/078")]})
    n, _ = run_ct(sets, cards, ct)
    assert n == 0 and "altImage" not in cards[0]


def test_ct_unnumbered_set_unique_and_duplicate_names():
    sets, cards = ja_sets_cards("PMCG1", "x", [("001", "ピカチュウ"), ("002", "フシギダネ"), ("003", "ヒトカゲ")])
    species = {"ピカチュウ": "Pikachu", "フシギダネ": "Bulbasaur", "ヒトカゲ": "Charmander"}
    ct = FakeCT([{"id": 1, "code": "pmcg1", "name": "n"}],
                {1: [ct_bp("Pikachu"), ct_bp("Pikachu"), ct_bp("Bulbasaur"), ct_bp("Charmander Holo", None),
                     ct_bp("Charmander Foo", None)]})
    n, _ = run_ct(sets, cards, ct, species=species)
    assert n == 1
    assert "altImage" not in cards[0]  # duplicate name: no image
    assert "altImage" in cards[1]
    assert "altImage" not in cards[2]  # two prefix matches: ambiguous


def test_ct_sealed_product_skipped():
    sets, cards = ja_sets_cards("PMCG1", "x", [("001", "ピカチュウ")])
    ct = FakeCT([{"id": 1, "code": "pmcg1", "name": "n"}], {1: [ct_bp("Pikachu Starter Deck"), ct_bp("Pikachu")]})
    n, _ = run_ct(sets, cards, ct, species={"ピカチュウ": "Pikachu"})
    assert n == 1
    assert cards[0]["altImage"].endswith("preview_Pikachu.jpg")  # not ambiguous: the deck is ignored
    sets, cards = ja_sets_cards("PMCG1", "x", [("001", "ピカチュウ")])
    ct = FakeCT([{"id": 1, "code": "pmcg1", "name": "n"}], {1: [ct_bp("Pikachu Booster Box")]})
    assert run_ct(sets, cards, ct, species={"ピカチュウ": "Pikachu"})[0] == 0


def test_ct_no_token_and_errors_do_not_fail():
    assert bp.make_cardtrader_client({}) is None
    assert isinstance(bp.make_cardtrader_client({"CARDTRADER_TOKEN": "t"}), bp.CardTraderClient)
    sets, cards = ja_sets_cards("sv1", "x", [("001", "A")])
    n, logs = run_ct(sets, cards, None)
    assert n == 0 and "altImage" not in cards[0] and any("CARDTRADER_TOKEN" in m for m in logs)
    n, logs = run_ct(sets, cards, FakeCT([], {}, fail=True))
    assert n == 0 and any("failed" in m for m in logs)


def test_ct_normalization_and_data_files():
    assert bp.norm_set_name("Pokémon Jungle (Japanese)") == "pokemonjungle"
    assert bp.number_part("015/062 ©1999") == 15 and bp.number_part("009/165R-g") == 9 and bp.number_part("x") is None
    assert len(bp.load_ja_set_names()) > 100 and bp.load_ja_species()["ピカチュウ"] == "Pikachu"


def test_fetch_content_ja_uses_injected_cardtrader():
    db = make_db("ja")
    for cid in ("a1-1", "a1-2"):
        db[f"{bp.API}/ja/cards/{cid}"]["set"] = {"id": "a1"}
        db[f"{bp.API}/ja/cards/{cid}"]["localId"] = cid[-1]
    ct = FakeCT([{"id": 1, "code": "a1", "name": "A"}], {1: [ct_bp("X", "1"), ct_bp("Y", "2")]})
    c = bp.fetch_pack_content("ja", get=fake_get(db), head=lambda url: 404, cardtrader=ct, log=lambda *_: None)
    assert all(x["altImageSource"] == "cardtrader" for x in c["cards"] if x["id"].startswith("a1"))


# ---- Limitless, aliases, Lv suffix, owner/prefix names ----
def test_limitless_url_mapping_and_skips():
    c = {"id": "x", "localId": "001", "set": {"id": "SV-P"}}
    assert bp.limitless_url(c, "SV") == f"{bp.LIMITLESS_CDN}/SVP/SVP_1_R_JP.png"
    assert bp.limitless_url({"localId": "050", "set": {"id": "M-P"}}, "M").endswith("/MP/MP_50_R_JP.png")
    assert bp.limitless_url({"localId": "12", "set": {"id": "SM3p"}}, "SM").endswith("/SM3p/SM3p_12_R_JP.png")
    for serie in ("PMCG", "neo", "VS", "web", "e", "PCG"):
        assert bp.limitless_url({"localId": "1", "set": {"id": "q"}}, serie) is None
    assert bp.limitless_url({"localId": "?", "set": {"id": "SV-P"}}, "SV") is None


def test_add_limitless_images_head_and_failures():
    sets, cards = ja_sets_cards("SV-P", "P", [("001", "A"), ("002", "B"), ("003", "C"), ("004", "D")])
    sets[0]["serie"] = {"id": "SV"}
    cards[3]["altImage"] = "https://cardtrader.com/x.jpg"
    cards[3]["altImageSource"] = "cardtrader"

    def head(url):
        if url.endswith("SVP_1_R_JP.png"):
            return 200
        if url.endswith("SVP_2_R_JP.png"):
            raise bp.BuildError("down")
        return 404

    n = bp.add_limitless_images("ja", sets, cards, head=head, log=lambda *_: None)
    assert n == 1
    assert cards[0]["altImage"].endswith("SVP_1_R_JP.png") and cards[0]["altImageSource"] == "limitless"
    assert sets[0]["cards"][0]["altImageSource"] == "limitless"
    assert "altImage" not in cards[1] and "altImage" not in cards[2]
    assert cards[3]["altImageSource"] == "cardtrader"


def test_ct_alias_match_beats_code_and_name():
    sets, cards = ja_sets_cards("PMCG2", "x", [("001", "ニドラン♀")])
    ct = FakeCT([{"id": 1, "code": "pmcg2", "name": "Wrong"}, {"id": 2, "code": "jun", "name": "Pokémon Jungle"}],
                {1: [ct_bp("Nidoran F")], 2: [ct_bp("Nidoran ♀"), ct_bp("Oddish")]})
    n, _ = run_ct(sets, cards, ct, species={"ニドラン♀": "Nidoran ♀"})
    assert n == 1 and ct.calls == [2]
    assert all(bp.CT_SET_ALIASES[k] for k in ("PMCG1", "neo4", "VS1", "web1", "SM1p"))


def test_strip_level_and_exact_match():
    assert bp.strip_level("Brock's Zubat Lv.11") == "Brock's Zubat"
    assert bp.strip_level("Dark Gloom Lv. 21 (Holo)") == "Dark Gloom"
    assert bp.strip_level("Pikachu") == "Pikachu"
    sets, cards = ja_sets_cards("neo1", "x", [("1", "ヒノアラシ")])
    ct = FakeCT([{"id": 1, "code": "gstnw", "name": "n"}], {1: [ct_bp("Cyndaquil Lv.12"), ct_bp("Cyndaquil Holo Lv.12")]})
    n, _ = run_ct(sets, cards, ct, species={"ヒノアラシ": "Cyndaquil"})
    assert n == 1 and cards[0]["altImage"].endswith("preview_Cyndaquil Lv.12.jpg")


def test_owner_and_prefix_names():
    sp = {"ズバット": "Zubat", "ナゾノクサ": "Oddish", "ギャラドス": "Gyarados", "ゴルバット": "Golbat",
          "コイル": "Magnemite"}
    assert bp.english_card_name("タケシのズバット", sp) == ("Brock's Zubat", False)
    assert bp.english_card_name("マチスのコイル", sp) == ("Lt. Surge's Magnemite", False)
    assert bp.english_card_name("ロケット団のズバット", sp) == ("Rocket's Zubat", False)
    assert bp.english_card_name("わるいゴルバット", sp) == ("Dark Golbat", False)
    assert bp.english_card_name("ひかるギャラドス", sp) == ("Shining Gyarados", False)
    assert bp.english_card_name("ズバット", sp) == ("Zubat", True)
    assert bp.english_card_name("タケシのミュウ", sp) is None
    sets, cards = ja_sets_cards("PMCG5", "x", [("1", "タケシのズバット"), ("2", "エリカのナゾノクサ"),
                                               ("3", "わるいゴルバット")])
    ct = FakeCT([{"id": 1, "code": "gls", "name": "n"}],
                {1: [ct_bp("Brock's Zubat Lv.11"), ct_bp("Zubat Lv.9"), ct_bp("Erika's Oddish Lv.10"),
                     ct_bp("Erika's Oddish Lv.15"), ct_bp("Dark Golbat Lv.30")]})
    n, _ = run_ct(sets, cards, ct, species=sp)
    assert n == 2
    assert cards[0]["altImage"].endswith("Brock's Zubat Lv.11.jpg")
    assert "altImage" not in cards[1]  # two Erika's Oddish: ambiguous, no photo
    assert cards[2]["altImage"].endswith("Dark Golbat Lv.30.jpg")


def test_stray_numbers_in_old_set_use_names():
    sets, cards = ja_sets_cards("PMCG5", "x", [("1", "タケシのズバット")])
    ct = FakeCT([{"id": 1, "code": "gls", "name": "n"}],
                {1: [ct_bp("Brock's Zubat Lv.11"), ct_bp("Erika's Bellsprout Lv.15", "069"), ct_bp("Other"), ct_bp("Y")]})
    assert run_ct(sets, cards, ct, species={"ズバット": "Zubat"})[0] == 1


# ---- CardTrader card lists for sets TCGdex lists without cards ----
def ct_v(name, number, version=None):
    d = ct_bp(name, number)
    if version:
        d["version"] = version
    return d


def empty_set(set_id, official, name="ハートゴールドコレクション"):
    return {"id": set_id, "name": name, "serie": {"id": "L", "name": "LEGEND"},
            "cardCount": {"official": official, "total": official}, "cards": []}


def run_lists(sets, cards, client, names=None, species=None):
    logs = []
    n = bp.add_cardtrader_card_lists("ja", sets, cards, client, names or {}, species or {}, log=logs.append)
    return n, logs


def test_ct_list_fills_empty_set_with_japanese_names():
    sets, cards = [empty_set("L1a", 4)], []
    bps = [ct_v("Weedle", "001", "001/004"), ct_v("Ho-Oh Legend", "002", "002/004"),
           ct_v("Slowking", "003", "Holo Rare | 003/004"), ct_v("Slowking", "003/004m", "Mirror Card 3/004"),
           ct_v("Bill", "004", "004/004"), ct_v("Alph Lithograph", "005", "005/004"),
           ct_v("Grass Energy", None, "2009"), ct_v("HeartGold Collection Booster", None)]
    ct = FakeCT([{"id": 9, "code": "l1", "name": "HeartGold Collection"}], {9: bps})
    species = {"ビードル": "Weedle", "ホウオウ": "Ho-Oh", "ヤドキング": "Slowking"}
    n, logs = run_lists(sets, cards, ct, names={"L1a": "HeartGold Collection"}, species=species)
    assert n == 1 and "L1a=l1" in logs[-1]
    assert [c["localId"] for c in sets[0]["cards"]] == ["001", "002", "003", "004", "005"]
    assert [c["name"] for c in cards] == ["ビードル", "ホウオウLEGEND", "ヤドキング", "Bill", "Alph Lithograph"]
    slowking = cards[2]
    assert slowking["id"] == "L1a-003" and slowking["set"] == {"id": "L1a", "name": "ハートゴールドコレクション"}
    assert slowking["altImageSource"] == "cardtrader" and slowking["dataSource"] == "cardtrader"
    assert "Slowking" in slowking["altImage"] and sets[0]["cards"][2]["altImage"] == slowking["altImage"]
    assert sets[0]["cardCount"] == {"official": 4, "total": 5} and sets[0]["cardsSource"] == "cardtrader"


def test_ct_list_name_beats_colliding_code():
    # CardTrader "bw1b" is Black Collection, while TCGdex BW1b is White Collection: the English name decides
    sets, cards = [empty_set("BW1b", 3, "ホワイトコレクション")], []
    ct = FakeCT([{"id": 1, "code": "bw1b", "name": "Black Collection"}, {"id": 2, "code": "bw1", "name": "White Collection"}],
                {1: [ct_v("Sewaddle", f"00{i}/003") for i in (1, 2, 3)],
                 2: [ct_v("Snivy", f"00{i}", f"00{i}/003") for i in (1, 2, 3)]})
    n, _ = run_lists(sets, cards, ct, names={"BW1b": "White Collection"}, species={"ツタージャ": "Snivy"})
    assert n == 1 and ct.calls == [2] and {c["name"] for c in cards} == {"ツタージャ"}


def test_ct_list_code_only_needs_matching_total():
    sets, cards = [empty_set("DS", 3)], []
    ct = FakeCT([{"id": 1, "code": "ds", "name": "EX Delta Species"}], {1: [ct_v("A", f"00{i}", f"{i}/113") for i in (1, 2, 3)]})
    n, logs = run_lists(sets, cards, ct)
    assert n == 0 and cards == [] and sets[0]["cards"] == [] and "still empty: DS" in logs[-1]


def test_ct_list_wrong_official_count_fixed_by_name_match():
    sets, cards = [empty_set("L2", 3, "よみがえる伝説")], []
    ct = FakeCT([{"id": 1, "code": "l2", "name": "Reviving Legends"}], {1: [ct_v("A", f"00{i}", f"00{i}/004") for i in (1, 2, 3, 4)]})
    n, _ = run_lists(sets, cards, ct, names={"L2": "Reviving Legends"})
    assert n == 1 and len(cards) == 4 and sets[0]["cardCount"]["official"] == 4


def test_ct_list_skips_chinese_sets_full_sets_and_errors():
    full = {"id": "S9", "name": "x", "cardCount": {"official": 1}, "cards": [{"id": "S9-001", "localId": "001"}]}
    sets, cards = [empty_set("CS1a", 3), full], []
    ct = FakeCT([{"id": 1, "code": "cs1a", "name": "n"}, {"id": 2, "code": "s9", "name": "n"}], {})
    assert run_lists(sets, cards, ct)[0] == 0 and ct.calls == [] and cards == []
    assert run_lists([empty_set("L1a", 3)], [], FakeCT([], {}, fail=True))[0] == 0
    assert run_lists([empty_set("L1a", 3)], [], None)[0] == 0


def test_japanese_card_name_prefixes_and_suffixes():
    sp = {"Groudon": "グラードン", "Charizard": "リザードン", "Vulpix": "ロコン", "Mr. Mime": "バリヤード"}
    assert bp.japanese_card_name("Primal Groudon ex", sp) == "ゲンシグラードンex"
    assert bp.japanese_card_name("M Charizard EX", sp) == "MリザードンEX"
    assert bp.japanese_card_name("Alolan Vulpix", sp) == "アローラロコン"
    assert bp.japanese_card_name("Mr. Mime", sp) == "バリヤード"
    assert bp.japanese_card_name("Charizard Star", sp) == "Charizard Star"
    assert bp.japanese_card_name("Professor Elm's Training Method", sp) == "Professor Elm's Training Method"


def test_fetch_content_ja_fills_empty_set_before_images():
    base = f"{bp.API}/ja"
    db = {f"{base}/sets": [{"id": "L1a", "name": "H"}], f"{base}/sets/L1a": empty_set("L1a", 3, "H")}
    ct = FakeCT([{"id": 1, "code": "l1", "name": "HeartGold Collection"}], {1: [ct_v("A", f"00{i}", f"00{i}/003") for i in (1, 2, 3)]})
    heads = []
    c = bp.fetch_pack_content("ja", get=fake_get(db), head=lambda url: heads.append(url) or 404, cardtrader=ct,
                              log=lambda *_: None)
    assert [x["id"] for x in c["cards"]] == ["L1a-001", "L1a-002", "L1a-003"]
    assert len(c["sets"][0]["cards"]) == 3
    assert any("/ja/L/L1a/001/" in u for u in heads)  # the TCGdex asset server is still tried first
