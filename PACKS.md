# Catalog packs / Pacchetti catalogo

## Italiano

Ogni settimana (lunedi' 03:17 UTC) e a richiesta (Actions, "Build catalog packs", Run workflow) la GitHub Action
[`build-packs.yml`](.github/workflows/build-packs.yml) scarica da TCGdex (`https://api.tcgdex.net/v2/{lang}/sets`,
`/sets/{id}`, `/cards/{id}`) tutti i set e le carte con il dettaglio completo, per ogni lingua elencata in
[`languages.json`](languages.json), e pubblica un pacchetto per lingua piu' un indice. Le immagini non sono incluse
(restano su TCGdex, l'app compone gli URL dal campo `image`), i prezzi nemmeno (sono in [`PRICES.md`](PRICES.md), aggiornati ogni giorno: `pricing` e' rimosso
dalle carte, e anche `updated`, che cambierebbe l'hash senza che cambi il contenuto).

Per aggiungere o togliere una lingua basta modificare `languages.json` (`{"languages":[{"code":"en"},...]}`,
codici TCGdex) e rilanciare il workflow: la lingua aggiunta viene costruita, quella tolta sparisce dall'indice e il
suo file viene cancellato dalla release.

Solo per `ja`: TCGdex non ha il campo `image` per molte carte giapponesi (Sole e Luna, Spada e Scudo) anche se le
immagini esistono sul server. Per ogni carta `ja` senza `image` la build fa una HEAD su
`https://assets.tcgdex.net/ja/{serie}/{set}/{localId}/low.webp` (16 in parallelo, con retry su 429/5xx; 404 = assente)
e, se risponde 200, scrive `image` = `https://assets.tcgdex.net/ja/{serie}/{set}/{localId}` (URL base, come le altre) sia
nella carta sia nella lista carte del set. Le carte che hanno gia' `image` non cambiano; quante immagini sono state
aggiunte viene stampato nel log.

Solo per `ja`, dopo il passo del server asset: per le carte ancora senza `image` la build usa l'API CardTrader
(`https://api.cardtrader.com/api/v2`, token nel secret `CARDTRADER_TOKEN`; se manca o CardTrader non risponde la build
prosegue senza, solo log). Set: sigla TCGdex minuscola = `code` dell'espansione CardTrader, altrimenti nome inglese del
set (tabella [`data/ja_set_names.json`](data/ja_set_names.json), copia di `JapaneseSetNames.kt` dell'app) uguale al nome
dell'espansione dopo la normalizzazione (minuscolo, senza accenti, senza le parole "jp"/"japanese", solo lettere e
cifre); l'abbinamento deve essere univoco. Carta: parte numerica di `localId` (zeri iniziali ignorati) = parte numerica
del `collector_number`; nei set senza numeri (vecchie serie) per nome inglese del Pokemon
([`data/ja_species.tsv`](data/ja_species.tsv), copia di `ja_species.tsv` dell'app) solo se un unico blueprint del set ha
quel nome (prefisso ammesso solo se unico). I prodotti sigillati (senza numero, nome con Booster/Box/Deck/Pack...) sono
ignorati. Il pacchetto aggiunge alla carta e alla sua voce nella lista del set `altImage` (URL completo: immagine a
dimensione piena `https://cardtrader.com` + `image.url`, altrimenti `image_url`) e `altImageSource` = `"cardtrader"`.
Campi nuovi, `schemaVersion` invariato. Per aggiornare le due tabelle (nuovi set/Pokemon) rigenerarle dall'app:
`JapaneseSetNames.kt` -> JSON `{ "setId": "English name" }` ordinato per chiave; `ja_species.tsv` copiato tale e quale.

Solo `ja`, primo passo (prima del server asset): TCGdex elenca circa 80 set giapponesi (ADV, LEGEND come HeartGold
Collection e SoulSilver Collection, BW, XY, primi Spada e Scudo come Shiny Star V) con nome e numero di carte ma con la
lista carte vuota, e l'app nasconde i set vuoti. Per questi set (esclusi gli id `CS*`, set cinesi messi sotto `ja`) la
build ricostruisce la lista dall'espansione CardTrader corrispondente. Candidati in ordine: stesso nome inglese
(tabella `ja_set_names.json`), tabella alias, stessa sigla; vince il primo i cui blueprint numerati (non sigillati)
coprono almeno l'80% del totale ufficiale stampato come "n/totale" (almeno un terzo con il totale scritto; le sigle
CardTrader non seguono sempre TCGdex: `bw1b` e' Black Collection, che su TCGdex e' BW1a). Se TCGdex ha il totale
sbagliato (Reviving Legends 70, stampato /080) un candidato trovato per nome o alias puo' usare il proprio totale
stampato, che diventa `cardCount.official`. Una carta per numero (varianti "mirror"/"011h": vince il numero piu'
semplice), anche oltre il totale (segrete): `id` `{set}-{nnn}`, `localId` a 3 cifre, `name` in giapponese se e' una
specie (con prefissi sicuri Alolan/Galarian/Hisuian/Paldean/Mega/M/Primal/Team Rocket's e suffissi latini ex, EX, GX,
V, VMAX, VSTAR, LV.X, LEGEND..., scritto come TCGdex: `ホウオウLEGEND`), altrimenti il nome inglese di CardTrader;
`set`, `altImage`/`altImageSource` = `"cardtrader"`, `dataSource` = `"cardtrader"`. Il set riceve `cards`,
`cardsSource` = `"cardtrader"` e `cardCount.total` almeno pari alle carte. Senza token o con CardTrader giu' i set
restano vuoti (solo log). Quando TCGdex riempira' un set, il passo non lo tocca piu'. Alias aggiunti: ADV1 `exp`,
ADV5 `uns`, CP6 `ep20`, XY11a `xy11f`, XY11b `xy11`.

### URL stabile (senza autenticazione)

Release GitHub con tag fisso `catalog-packs`; gli asset vengono sostituiti sul posto:

- indice: <https://github.com/mdainelli/justanothertcgapp-catalog/releases/download/catalog-packs/index.json>
- pacchetto: `https://github.com/mdainelli/justanothertcgapp-catalog/releases/download/catalog-packs/{lang}.json.gz`

(Gli URL fanno redirect a un CDN: l'app deve seguire i redirect. Il repo deve restare pubblico.)

### Indice (`index.json`)

```json
{ "schemaVersion": 1, "generated": "2026-11-23",
  "packs": [ { "lang": "en", "file": "en.json.gz", "schemaVersion": 1, "version": "2026-11-23",
               "date": "2026-11-23", "contentHash": "<sha256 del JSON non compresso>",
               "sha256": "<sha256 del file .gz>", "size": 1234567, "uncompressedSize": 12345678,
               "setCount": 200, "cardCount": 20000 } ] }
```

- `version`/`date`: giorno (UTC) dell'ultima volta in cui il contenuto di quella lingua e' cambiato. Un pacchetto
  invariato mantiene voce, versione e file: l'app scarica solo se `version` (o `sha256`) e' diverso da quello locale.
- `sha256`: hash del file `.gz` scaricato, per verificare il download. `contentHash`: hash del contenuto (e' quello
  usato per decidere se ripubblicare). `size`: byte del `.gz`.
- `schemaVersion`: versione del formato; l'app ignora i pacchetti con schema maggiore di quello che conosce.
  Cambi retrocompatibili (campi nuovi) non lo incrementano.

### Pacchetto (`{lang}.json.gz`)

JSON UTF-8 compresso con gzip, chiavi ordinate, senza spazi:

```json
{ "schemaVersion": 1, "lang": "en",
  "sets":  [ <risposta di GET /v2/{lang}/sets/{id}>, ... ],
  "cards": [ <risposta di GET /v2/{lang}/cards/{id}, senza pricing/updated>, ... ] }
```

Entrambe le liste sono ordinate per `id`. Sono le risposte TCGdex invariate (stessi nomi di campo di `Dtos.kt`
dell'app): per i set `id, name, logo, symbol, releaseDate, serie, cardCount, cards[{id, localId, name, image}]`
(piu' `abbreviation, legal`); per le carte `id, localId, name, image` (URL base, senza qualita'/estensione),
`category, rarity, illustrator, hp, types, stage, evolveFrom, regulationMark, dexId, description, variants,
attacks, abilities, weaknesses, resistances, retreat, level, suffix, energyType, trainerType, effect, set`, e tutti
gli altri campi che TCGdex aggiunge. I campi assenti mancano; `hp`, `level`, `damage` possono essere numero o stringa.

### Ripubblicazione

La Action scarica l'`index.json` pubblicato, ricostruisce tutto e carica solo le lingue il cui `contentHash` e'
cambiato (l'indice per ultimo). Se il numero di carte di una lingua scende sotto il 50% del precedente la build
fallisce senza pubblicare. Le richieste usano User-Agent proprio, 8 richieste in parallelo e ritentano 429/5xx
(TCGdex da' ~8% di 503) con backoff.

Build locale di prova: `python3 scripts/build_packs.py --only-set swsh12.5 --out /tmp/dist` (mai da pubblicare).
Test (senza rete): `python3 -m pytest scripts/tests/test_build_packs.py`.

Solo `ja`, dopo CardTrader: per le carte ancora senza `image` e `altImage` la build prova Limitless TCG (terza fonte,
immagini JP). URL candidato `https://limitlesstcg.nyc3.cdn.digitaloceanspaces.com/tpc/{CODE}/{CODE}_{N}_R_JP.png`, con
`N` = numero senza zeri iniziali e `CODE` = id del set TCGdex (eccezioni: `SV-P` -> `SVP`, `M-P` -> `MP`); le serie
PMCG, neo, VS, web, e, PCG (che Limitless non ha) sono saltate. Un HEAD (8 in parallelo): 200 -> `altImage` = URL e
`altImageSource` = `"limitless"` sulla carta e nella lista del set; errore o irraggiungibile = mancante, la build non
fallisce. Il numero di immagini aggiunte e' nel log.

CardTrader, set vecchi: tabella di alias esplicita id TCGdex -> `code` CardTrader (PMCG1 `1ep`, PMCG2 `jun`, PMCG3 `myf`,
PMCG4 `rog`, PMCG5 `gls`, PMCG6 `gcd`, neo1 `gstnw`, neo2 `ctr`, neo3 `awl`, neo4 `del`, VS1 `pvs`, web1 `pwe`, SM1p
`sm1plus`) controllata prima di codice/nome. Nei set senza numeri i nomi si confrontano interi e senza distinzione
di maiuscole, tolto il suffisso di livello (" Lv.11"); il nome inglese usa la tabella specie piu' prefissi
(わるい Dark, ひかる Shining, ライト Light) e proprietari ("XのY" -> "X's Y": タケシ Brock, カスミ Misty, マチス Lt. Surge,
エリカ Erika, ナツメ Sabrina, キョウ Koga, カツラ Blaine, サカキ Giovanni, ロケット団/R団 Rocket, ...). Match solo se un
unico blueprint ha esattamente quel nome, altrimenti niente (mai una foto sbagliata).

## English

Weekly (Mondays 03:17 UTC) and on demand, the `build-packs.yml` Action downloads every set and full card details
from TCGdex for each language in `languages.json` and publishes one gzipped JSON pack per language plus an
`index.json` to the GitHub Release with the fixed tag `catalog-packs` (assets replaced in place). Stable,
auth-free URLs:

- `https://github.com/mdainelli/justanothertcgapp-catalog/releases/download/catalog-packs/index.json`
- `https://github.com/mdainelli/justanothertcgapp-catalog/releases/download/catalog-packs/{lang}.json.gz`

Follow redirects. Each index entry has `lang, file, schemaVersion, version, date, contentHash, sha256, size,
uncompressedSize, setCount, cardCount`; a language is re-uploaded only when its `contentHash` changed, otherwise
its entry (and version) is kept. Pack = `{schemaVersion, lang, sets[], cards[]}` with the unmodified TCGdex set and
card documents (cards without `pricing`/`updated`), sorted by id. No images; prices are in [PRICES.md](PRICES.md) (daily). Formats are versioned by
`schemaVersion`; additive changes keep it.

For `ja` only, cards without an `image` field are looked up on the TCGdex asset server: the build sends a HEAD to
`https://assets.tcgdex.net/ja/{serie}/{set}/{localId}/low.webp` (16 in parallel, retries on 429/5xx/network errors,
404 = missing) and on 200 sets `image` to the base URL `https://assets.tcgdex.net/ja/{serie}/{set}/{localId}` on the
card and in the set's card list. Cards that already have `image` are untouched; the number of added images is logged.

`ja` only, after the asset-server step: for cards still without `image` the build uses the CardTrader API
(`https://api.cardtrader.com/api/v2`, token in the `CARDTRADER_TOKEN` secret; without it, or if CardTrader is down, the
build continues and only logs). Set: lowercased TCGdex id = CardTrader expansion `code`, else the English set name
(table [`data/ja_set_names.json`](data/ja_set_names.json), a copy of the app's `JapaneseSetNames.kt`) equal to the
expansion name after normalization (lowercase, no accents, without the words "jp"/"japanese", letters and digits only);
the match must be unique. Card: numeric part of `localId` (leading zeros ignored) = numeric part of `collector_number`;
in sets without numbers (old series) by English Pokemon name ([`data/ja_species.tsv`](data/ja_species.tsv), a copy of
the app's `ja_species.tsv`) only when exactly one blueprint of the set has that name (prefix match only if unique).
Sealed products (no number, name with Booster/Box/Deck/Pack...) are ignored. The pack adds `altImage` (full URL:
full-size `https://cardtrader.com` + `image.url`, else `image_url`) and `altImageSource` = `"cardtrader"` to the card
and to its entry in the set's card list. New fields, `schemaVersion` unchanged. To refresh the two tables (new
sets/Pokemon) regenerate them from the app: `JapaneseSetNames.kt` -> JSON `{ "setId": "English name" }` sorted by key;
`ja_species.tsv` copied as is.

`ja` only, after CardTrader: cards still without `image` and `altImage` are tried on Limitless TCG (third source,
Japanese images). Candidate URL `https://limitlesstcg.nyc3.cdn.digitaloceanspaces.com/tpc/{CODE}/{CODE}_{N}_R_JP.png`,
`N` = number without leading zeros, `CODE` = TCGdex set id (exceptions: `SV-P` -> `SVP`, `M-P` -> `MP`); the series
PMCG, neo, VS, web, e, PCG (not on Limitless) are skipped. One HEAD each (8 in parallel): 200 -> `altImage` = URL and
`altImageSource` = `"limitless"` on the card and in the set's card list; an error or unreachable host counts as
missing and never fails the build. The number of added images is logged.

CardTrader, old sets: an explicit alias table TCGdex id -> CardTrader `code` (PMCG1 `1ep`, PMCG2 `jun`, PMCG3 `myf`,
PMCG4 `rog`, PMCG5 `gls`, PMCG6 `gcd`, neo1 `gstnw`, neo2 `ctr`, neo3 `awl`, neo4 `del`, VS1 `pvs`, web1 `pwe`, SM1p
`sm1plus`) is checked before code/name matching. In sets without numbers, full names are compared exactly
(case-insensitive) after stripping the level suffix (" Lv.11"); the English name is the species table plus prefixes
(わるい Dark, ひかる Shining, ライト Light) and owners ("XのY" -> "X's Y": タケシ Brock, カスミ Misty, マチス Lt. Surge,
エリカ Erika, ナツメ Sabrina, キョウ Koga, カツラ Blaine, サカキ Giovanni, ロケット団/R団 Rocket, ...). A card matches
only when exactly one blueprint has that exact name, otherwise nothing (never a wrong photo).

`ja` only, first step (before the asset server): TCGdex lists about 80 Japanese sets (ADV, LEGEND such as HeartGold
Collection and SoulSilver Collection, BW, XY, early Sword & Shield such as Shiny Star V) with a name and card count but
an empty card list, and the app hides empty sets. For these sets (except `CS*` ids, Chinese sets filed under `ja`) the
build rebuilds the list from the matching CardTrader expansion. Candidates in order: same English name, alias table,
same code; the first whose numbered, non-sealed blueprints cover at least 80% of the official total printed as
"n/total" (at least a third showing the total) wins (CardTrader codes do not always follow TCGdex: `bw1b` is Black
Collection, TCGdex BW1a). When TCGdex has a wrong total (Reviving Legends 70, printed /080) a candidate found by name or
alias may use its own printed total, which becomes `cardCount.official`. One card per number (plainest collector
number wins), secret cards past the total included: `id` `{set}-{nnn}`, 3-digit `localId`, `name` in Japanese when it
is a species (safe prefixes and Latin suffixes, written like TCGdex: `ホウオウLEGEND`), else CardTrader's English
name; `set`, `altImage`/`altImageSource` = `"cardtrader"`, `dataSource` = `"cardtrader"`. The set gets `cards`,
`cardsSource` = `"cardtrader"` and `cardCount.total` at least the number of cards. Without the token or with
CardTrader down the sets stay empty (log only). Once TCGdex fills a set the step leaves it alone. New aliases: ADV1
`exp`, ADV5 `uns`, CP6 `ep20`, XY11a `xy11f`, XY11b `xy11`.
