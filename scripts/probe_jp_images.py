"""One-off probe: where can images of Japanese cards missing on TCGdex come from? Writes probe-results/."""
import gzip, json, os, re, sys, time, urllib.parse, urllib.request, urllib.error
import concurrent.futures as cf

UA = {"User-Agent": "justanothertcgapp-catalog-probe/1.0"}
OUT = "probe-results"
os.makedirs(OUT, exist_ok=True)


def req(url, headers=None, method="GET", tries=5):
    h = dict(UA, **(headers or {}))
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=h, method=method), timeout=60) as r:
                return r.status, r.read() if method == "GET" else b""
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and i < tries - 1:
                time.sleep(2 * i + 1); continue
            return e.code, e.read() if method == "GET" else b""
        except Exception:
            time.sleep(2 * i + 1)
    return 0, b""


def tcgdex():
    st, body = req("https://api.tcgdex.net/v2/ja/sets")
    sets = json.loads(body)
    def detail(s):
        st, b = req("https://api.tcgdex.net/v2/ja/sets/" + urllib.parse.quote(s["id"], safe=""))
        return json.loads(b) if st == 200 else None
    with cf.ThreadPoolExecutor(8) as ex:
        details = [d for d in ex.map(detail, sets) if d]
    todo, out_sets = [], []
    for d in details:
        serie = d.get("serie", {}).get("id")
        out_sets.append({"id": d["id"], "name": d["name"], "serie": serie, "releaseDate": d.get("releaseDate"),
                         "cards": len(d.get("cards", []))})
        for c in d.get("cards", []):
            if not c.get("image"):
                todo.append({"set": d["id"], "serie": serie, "localId": c["localId"], "name": c["name"]})
    def probe(t):
        u = f"https://assets.tcgdex.net/ja/{t['serie']}/{t['set']}/{t['localId']}/low.webp"
        st, _ = req(u, method="HEAD", tries=3)
        return t, st == 200
    with cf.ThreadPoolExecutor(24) as ex:
        missing = [t for t, ok in ex.map(probe, todo) if not ok]
    json.dump({"sets": out_sets, "missing": missing}, open(f"{OUT}/tcgdex_ja.json", "w"), ensure_ascii=False)
    print("tcgdex: sets", len(out_sets), "missing images", len(missing))


def cardtrader():
    token = os.environ.get("CARDTRADER_TOKEN")
    if not token:
        print("no CARDTRADER_TOKEN"); return
    H = {"Authorization": "Bearer " + token}
    base = "https://api.cardtrader.com/api/v2"
    report = {}
    st, b = req(base + "/info", H); report["info_status"] = st
    st, b = req(base + "/games", H)
    games = json.loads(b) if st == 200 else {}
    games = games.get("array", games) if isinstance(games, dict) else games
    report["games"] = games
    poke = [g for g in games if "pok" in (g.get("name", "") + g.get("display_name", "")).lower()]
    report["pokemon_games"] = poke
    st, b = req(base + "/expansions", H)
    exps = json.loads(b) if st == 200 else []
    gids = {g["id"] for g in poke}
    exps = [e for e in exps if e.get("game_id") in gids]
    report["expansions"] = len(exps)
    slim = []
    sample_keys = None
    for i, e in enumerate(exps):
        st, b = req(f"{base}/blueprints/export?expansion_id={e['id']}", H)
        bps = json.loads(b) if st == 200 else []
        if bps and sample_keys is None:
            sample_keys = bps[0]
        slim.append({"id": e["id"], "code": e.get("code"), "name": e.get("name"), "game_id": e.get("game_id"),
                     "status": st,
                     "bps": [[bp.get("name"), (bp.get("fixed_properties") or {}).get("collector_number"),
                              bp.get("image_url") or (bp.get("image") or {}).get("url"),
                              bp.get("category_id"), bp.get("card_market_ids") or bp.get("cardmarket_ids"),
                              bp.get("tcg_player_id"), bp.get("version")] for bp in bps]})
        time.sleep(0.06)
    report["sample_blueprint"] = sample_keys
    with gzip.open(f"{OUT}/cardtrader_pokemon.json.gz", "wt", encoding="utf-8") as f:
        json.dump(slim, f, ensure_ascii=False)
    json.dump(report, open(f"{OUT}/cardtrader_report.json", "w"), ensure_ascii=False, indent=1)
    print("cardtrader: expansions", len(exps), "blueprints", sum(len(x["bps"]) for x in slim))


def other_sites():
    urls = [
        "https://www.pokemon-card.com/robots.txt",
        "https://www.pokemon-card.com/card-search/details.php/card/40000/regu/all",
        "https://www.pokemon-card.com/card-search/details.php/card/30000/regu/all",
        "https://www.pokemon-card.com/card-search/details.php/card/10000/regu/all",
        "https://www.pokemon-card.com/card-search/details.php/card/1000/regu/all",
        "https://limitlesstcg.com/robots.txt",
        "https://limitlesstcg.com/cards/jp",
        "https://limitlesstcg.com/cards/jp/SV1S/1",
        "https://limitlesstcg.com/cards/jp/SM1S/1",
        "https://limitlesstcg.com/cards/jp/XY1/1",
        "https://limitlesstcg.com/cards/jp/BW1/1",
    ]
    res = []
    for u in urls:
        st, b = req(u, tries=2)
        t = b.decode("utf-8", "replace")
        imgs = sorted(set(re.findall(r'(?:src|content)="([^"]+\.(?:png|jpg|jpeg|webp)[^"]*)"', t)))[:15]
        title = re.search(r"<title>(.*?)</title>", t, re.S)
        res.append({"url": u, "status": st, "title": title.group(1).strip()[:150] if title else None,
                    "images": imgs, "head": t[:1500] if u.endswith("robots.txt") else None})
        time.sleep(1)
    json.dump(res, open(f"{OUT}/other_sites.json", "w"), ensure_ascii=False, indent=1)
    print("other sites done")


if __name__ == "__main__":
    for f in (other_sites, cardtrader, tcgdex):
        try:
            f()
        except Exception as e:
            print(f.__name__, "failed:", repr(e))
