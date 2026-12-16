# YouTube → Discord értesítő

> 🔒 Beállítás előtt olvasd el a [SECURITY.md](SECURITY.md)-t. Abban van, mit véd a kód, és mit kell
> neked beállítani a fiókjaidon (2FA, a bot jogai, GitHub-beállítások).

Figyeli a megadott YouTube csatornákat, és egy Discord csatornába szól:

| Tartalom | Üzenet | Ping |
|---|---|---|
| Hosszú videó | „új videót töltött fel” | **@everyone** |
| Shorts | „új shortsot posztolt” | nincs |
| Élő adás | „élőzik!” (akkor, amikor ténylegesen elindul, nem a beütemezéskor) | **@everyone** |
| Premier | ugyanúgy, mint a sima videó, akkor, amikor elindul | **@everyone** |

Nem kell hozzá szerver: **ingyen fut a GitHub Actions-ön** (5 percenként néz rá),
vagy a saját gépeden, amíg be van kapcsolva. Discordon csak egy **webhook** kell,
bot-fiókot sem kell létrehozni.

---

## 1. Discord webhook létrehozása

1. Discordon a cél csatorna → **Csatorna szerkesztése** (fogaskerék) → **Integrációk** → **Webhookok** → **Új webhook**.
2. Adj neki nevet és képet (ez lesz a „bot” neve és képe), majd **Webhook URL másolása**.
3. Ezt az URL-t senkinek ne add oda, mert aki ismeri, az írni tud a csatornába.

## 2/A. Ingyenes futtatás GitHub Actions-ön (ajánlott, nem kell, hogy a géped menjen)

1. Csinálj egy GitHub fiókot, és egy **új, nyilvános (Public) repót**, pl. `yt-ertesito`.
   (Nyilvános repón a GitHub Actions korlátlanul ingyenes. Privát repón havi 2000 perc a keret,
   ez az 5 perces ütemezéshez kevés. A webhook titkosan van tárolva, nem látszik a repóban.)
2. Töltsd fel a mappa tartalmát: **Add file → Upload files**, és húzd be a fájlokat a
   `.github` mappával együtt. (Ha a `.github` mappát nem viszi fel, csináld meg kézzel:
   **Add file → Create new file**, a név `.github/workflows/check.yml`, a tartalom a fájlé.)
3. **Settings → Secrets and variables → Actions → New repository secret**
   - Név: `DISCORD_WEBHOOK_URL`, érték: a webhook URL
   - (nem kötelező) Név: `YOUTUBE_API_KEY`, lásd lent
4. **Actions** fül → ha kéri, engedélyezd a workflow-kat → **YouTube ellenőrzés** → **Run workflow**.
   Az első futás csak megjegyzi a meglévő videókat, nem küld semmit. Onnantól 5 percenként fut magától.

> Megjegyzés: a GitHub ütemezése néha 5–15 percet késik, főleg egész órakor. Ha ennél gyorsabb kell,
> használd a saját gépes módot, vagy állíts be egy ingyenes külső időzítőt (pl. cron-job.org),
> ami a GitHub API-n keresztül indítja a workflow-t.

## 2/B. Futtatás a saját gépen (hosting nélkül)

1. Másold le a `config.local.example.json`-t **`config.local.json`** néven, és írd bele a webhook URL-t.
2. Indítsd el az `inditas_helyben.bat`-ot. Amíg az ablak nyitva van, 5 percenként ellenőriz.
3. Próbaüzenet: `python bot.py --test`. Kipróbálás küldés nélkül: `python bot.py --dry-run`.

(Python 3.9 vagy újabb kell hozzá, más csomag nem.)

---

## Teszt: `!teszt`

Beküldi a csatornák legutóbbi tartalmait **TESZT** jelöléssel és **ping nélkül**, hogy lásd, hogyan
néznének ki élesben, és jól sorolja-e be őket (videó, shorts vagy élő). Minden üzenetnél jelzi,
hogy élesben pingelne-e.

| Parancs | Mit csinál |
|---|---|
| `!teszt` | csatornánként a legutóbbi hosszú videó, shorts és élő adás |
| `!teszt 5` | csatornánként az utolsó 5 tartalom (max. 15) |
| `!teszt gabi` | csak az a csatorna, amelynek a nevében vagy @nevében szerepel, hogy „gabi” |
| `!teszt 3 gabi` | a kettő együtt |

**Háromféleképpen indíthatod:**

1. **Discordon a `!teszt` beírásával.** Ehhez kell egy bot fiók, amelyik elolvassa a parancsot:
   1. <https://discord.com/developers/applications> → **New Application** → bal oldalt **Bot** →
      **Reset Token** → másold ki a tokent.
   2. Ugyanitt kapcsold be: **Message Content Intent**.
   3. **OAuth2 → URL Generator**: pipáld be a `bot` scope-ot, a jogosultságoknál a **View Channels**
      és a **Read Message History** jogot, nyisd meg a kapott linket, és add hozzá a szerverhez.
   4. Discordon: **Felhasználói beállítások → Speciális → Fejlesztői mód** be. Ezután jobb klikk a csatornán, amelyikbe
      a parancsot írnátok, majd **Csatornaazonosító másolása**, és ezt írd a `channels.json` `"command_channel_id"` mezőjébe.
   5. A tokent vedd fel GitHubon `DISCORD_BOT_TOKEN` néven a secretek közé
      (saját gépen a `config.local.json` `discord_bot_token` mezőjébe).
   - **Késés:** GitHub Actions-ön a bot csak 5 percenként néz rá a csatornára (néha még ritkábban), így a válasz
     néhány percet is késhet. Saját gépen futtatva 10 másodpercen belül válaszol.
   6. **Kötelező:** `"command_users": ["123456789012345678"]`. Csak az itt felsorolt Discord felhasználók
      indíthatják (jobb klikk a nevükön → Azonosító másolása). **Ha a lista üres, senki nem indíthatja.**
      Ez biztonsági alapbeállítás, hogy idegenek ne spamelhessék a parancsot.
   - `"test_cooldown_seconds"`: két teszt között legalább ennyi másodpercnek el kell telnie (alapból 120, legalább 30).
   - A bot beállításainál kapcsold ki a **Public Bot** opciót. A további biztonsági lépések a [SECURITY.md](SECURITY.md)-ben vannak.
2. **GitHubon gombbal, azonnal:** **Actions → YouTube ellenőrzés → Run workflow**, pipáld be a
   **Teszt** mezőt, és ha kell, írj valamit a „Teszt beállítás” mezőbe (pl. `5` vagy `gabi`).
3. **Saját gépen:** `python bot.py --teszt`, `python bot.py --teszt 5 gabi`.
   Ha a végére `--dry-run`-t írsz, nem küld semmit Discordra, csak kiírja, mit küldene.

## Csatornák hozzáadása és törlése: `channels.json`

GitHubon a fájlra kattintva a ceruzaikonnal böngészőből is szerkesztheted, a következő futásnál már érvényes.

```json
"channels": [
  { "name": "Gabi", "handle": "@sajatcsatornam" },
  { "name": "Második csatorna", "handle": "https://www.youtube.com/@masik" },
  { "name": "Harmadik", "id": "UCxxxxxxxxxxxxxxxxxxxxxx" },
  { "name": "Szünetel", "handle": "@valami", "enabled": false }
]
```

- `handle`: a csatorna @neve vagy a teljes linkje. Az `id` (UC… kezdetű) is jó.
- `name`: ez a név jelenik meg az üzenetben (ha üres, a YouTube-os nevet használja).
- `enabled: false`: ideiglenesen kikapcsolja a csatornát.
- Új csatornánál az első kör csak megjegyzi a régi videókat, nem spamel.

**Csatornánkénti beállítások** (nem kötelezők, ezek az alapértékek):

```json
{ "handle": "@valami",
  "ping_videos": true,   "ping_live": true,   "ping_shorts": false,
  "post_videos": true,   "post_live": true,   "post_shorts": true }
```

Például egy mellékcsatornára, amelynek a videóira nem kell @everyone: `"ping_videos": false`.

**Üzenetszövegek:** a `messages` részben átírhatók. A helyettesítők: `{channel}`, `{title}`, `{url}`.
A bot neve és képe: `bot_name`, `bot_avatar_url`. Ha üresen hagyod, a webhooknál beállított nevet és képet használja.

---

## YouTube API kulcs (nem kötelező, de ajánlott)

Kulcs nélkül is működik: az élő adásokat a videó weboldaláról ismeri fel. Ha a YouTube egyszer
átírja az oldalt, vagy a GitHub szerveréről ellenőrző oldalt kap, az élő adás felismerése
megbízhatatlanná válhat. A hivatalos API kulccsal ez stabil, és bőven belefér az ingyenes keretbe
(napi 10 000 egység, egy ellenőrzés 1 egység, és csak az új videóknál kell).

1. <https://console.cloud.google.com/> → új projekt.
2. **APIs & Services → Library → YouTube Data API v3 → Enable**.
3. **Credentials → Create credentials → API key**, majd a kulcsnál **Restrict key → YouTube Data API v3**.
4. A kulcsot vedd fel `YOUTUBE_API_KEY` néven a GitHub secretek közé (vagy a `config.local.json`-ba).

---

## Hogyan működik

- 5 percenként lekéri minden csatorna nyilvános RSS-hírcsatornáját (ehhez nem kell kulcs).
- Új videónál eldönti a típusát:
  - a `youtube.com/shorts/ID` cím shortsnál megnyílik, sima videónál átirányít, így derül ki, hogy shorts-e;
  - az élő vagy beütemezett adást az API-ból vagy a videóoldalról ismeri fel.
- Beütemezett élőnél vagy premiernél még nem szól. Minden körben újra megnézi, és akkor pingel, amikor elindul.
  Ha az adás véget ér, mielőtt a bot észrevenné, nem küld utólagos pinget.
- A 48 óránál régebbi, csak most megjelent videókról (pl. privátból nyilvánosra állított régi videó) nem szól.
- Hogy mit küldött már el, azt a `state.json`-ban jegyzi meg. GitHubon ezt a workflow automatikusan visszamenti.
  Havonta egyszer akkor is frissíti, ha nem volt új videó, mert a GitHub 60 nap tétlenség után leállítaná az ütemezést.
