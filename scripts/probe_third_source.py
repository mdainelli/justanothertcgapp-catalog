"""One-off probe: third image source for Japanese cards still without image. Writes probe-results/."""
import json, os, re, time, urllib.request, urllib.error, urllib.parse
UA = {"User-Agent": "Mozilla/5.0 (justanothertcgapp-catalog-probe)"}
OUT = "probe-results"; os.makedirs(OUT, exist_ok=True)
def get(u):
    try:
        with urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=40) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:
        return 0, repr(e)
def head(u):
    try:
        with urllib.request.urlopen(urllib.request.Request(u, headers=UA, method="HEAD"), timeout=30) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:
        return 0
res = {"limitless": [], "official": [], "ct": []}
# Limitless JP card pages: promos and old sets
for path in ["SV-P/1", "SV-P/100", "SV-P/250", "M-P/1", "M-P/50", "MP/1", "neo4/1", "PMCG1/1", "SM-P/1", "SVP/1"]:
    st, t = get("https://limitlesstcg.com/cards/jp/" + path)
    imgs = sorted(set(re.findall(r'https://[^"\' ]+\.(?:png|jpg|webp)', t)))
    imgs = [i for i in imgs if "/tpc/" in i or "cards" in i.lower()][:6]
    title = re.search(r"<title>(.*?)</title>", t, re.S)
    res["limitless"].append({"path": path, "status": st, "title": title.group(1).strip() if title else None, "imgs": imgs})
    time.sleep(1)
# Limitless set list pages
for path in ["https://limitlesstcg.com/cards/jp/SV-P", "https://limitlesstcg.com/cards/jp/M-P"]:
    st, t = get(path)
    imgs = sorted(set(re.findall(r'https://[^"\' ]+\.(?:png|jpg|webp)', t)))
    res["limitless"].append({"path": path, "status": st, "count_imgs": len(imgs), "sample": imgs[:8]})
    time.sleep(1)
# Official site JSON search API
for q in ["regulation_sidebar_form=all&pg=1", "regulation_sidebar_form=all&pg=1&keyword=%E3%83%97%E3%83%AD%E3%83%A2"]:
    st, t = get("https://www.pokemon-card.com/card-search/resultAPI.php?" + q)
    try:
        j = json.loads(t); res["official"].append({"q": q, "status": st, "keys": list(j.keys()), "maxPage": j.get("maxPage"), "hitCnt": j.get("hitCnt"), "sample": (j.get("cardList") or [])[:3]})
    except Exception:
        res["official"].append({"q": q, "status": st, "body": t[:500]})
    time.sleep(1)
# Official detail pages of promos: details page shows set mark/number?
for cid in ["44000", "46000", "48000"]:
    st, t = get(f"https://www.pokemon-card.com/card-search/details.php/card/{cid}/regu/all")
    title = re.search(r"<title>(.*?)</title>", t, re.S)
    num = re.findall(r'class="subtext[^"]*"[^>]*>(.*?)<', t, re.S)[:3]
    img = re.findall(r'(/assets/images/card_images/large/[^"]+)', t)[:2]
    res["official"].append({"id": cid, "status": st, "title": title.group(1).strip() if title else None, "subtext": [re.sub(r"\s+", " ", x) for x in num], "img": img})
    time.sleep(1)
json.dump(res, open(f"{OUT}/third_source.json", "w"), ensure_ascii=False, indent=1)
print("done")
