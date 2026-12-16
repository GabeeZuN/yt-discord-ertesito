# Biztonság

Őszintén: feltörhetetlen szoftver nincs. Ezt a botot viszont úgy építettük fel, hogy kevés támadási felülete legyen,
és ha valami mégis kiszivárogna, az is csak kis kárt okozhasson. A legnagyobb kockázat nem maga a bot,
hanem a **GitHub- és a Discord-fiókod**. Ha azokat feltörik, a támadó bármit átírhat. Ezért a lenti
„Neked kell beállítani” rész a legfontosabb.

## Mit véd már a kód

| Támadás | Védelem |
|---|---|
| Valaki `@everyone`-t, szerep-pinget vagy hamis linket ír a videócímbe vagy a csatornanévbe | Minden külső szöveget semlegesít: az `@` nem pingel, a markdown-link, a spoiler és a kódblokk nem működik, a `discord.gg` meghívó és a `https://` link nem kattintható, a láthatatlan és irányváltó karakterek törlődnek. A címek hossza korlátozott. |
| A bot szerep- vagy felhasználó-pinget küld | A Discordnak küldött `allowed_mentions` beállítás miatt csak `@everyone` mehet ki, az is csak a hosszú videónál és az élőnél. Szerepet vagy felhasználót soha nem pingel. |
| Idegenek spamelik a `!teszt` parancsot | Alapból **senki** nem indíthatja. Csak a `command_users` listában név szerint megadott Discord-azonosítók. Botok, webhookok és rendszerüzenetek parancsát figyelmen kívül hagyja. Két teszt között legalább 2 percnek el kell telnie (min. 30 mp-re állítható). Egyszerre csak egy parancs fut, és a 15 percnél régebbi parancsokat nem dolgozza fel. |
| Trükkös parancsargumentum (`!teszt $(rm -rf /)`, ping, link) | Csak egy számot (max. 15) és egy egyszerű nevet fogad el, minden mást eldob. Az argumentum soha nem kerül parancssorba. |
| Webhook-cím, bot token vagy API kulcs a naplóban (nyilvános repóban az Actions napló mindenkinek látszik) | A naplóból minden titok és titoknak látszó szöveg ki van takarva (`***`), a GitHub is maszkolja a secreteket. Discordra soha nem kerül hibaüzenet-részlet. |
| A bot idegen szerverre küld adatot | Csak `https`-t használ, és csak a `youtube.com`, a `googleapis.com` és a `discord.com` címekre kapcsolódik, átirányításnál is ezt ellenőrzi. A webhook címét formátum szerint ellenőrzi, nem Discord-címre nem küld semmit. A TLS-tanúsítványt ellenőrzi. |
| Manipulált vagy hibás YouTube-válasz (XML-bomba, óriási válasz, furcsa azonosító) | A DTD-t és az entitásokat tartalmazó XML-t eldobja, 8 MB-nál nagyobb választ nem olvas be. Minden videó- és csatornaazonosítót szigorú mintával ellenőriz, mielőtt bármilyen címbe kerülne (path/header injection ellen). |
| Belenyúlnak a `state.json`-ba vagy a `channels.json`-ba | A betöltéskor minden mezőt ellenőriz, a hibás részeket eldobja. Ha a fájl sérült, nem omlik össze. Az üzenetsablonokat egyszerű szöveges cserével tölti ki (nem `str.format`), így a sablonból nem lehet a programhoz hozzáférni. |
| Véletlenül feltöltöd a titkokat tartalmazó `config.local.json`-t | A `.gitignore` kizárja. Ha mégis felkerül, a GitHubon a bot nem indul el, és figyelmeztet. |
| Ellátási lánc (feltört csomag vagy action) | Nincs egyetlen külső Python-csomag sem, csak a standard könyvtár. Egyetlen GitHub Action van (`actions/checkout`), az is **commit-SHA-ra rögzítve**. A Dependabot havonta felajánlja a biztonsági frissítést. |
| A workflow-n keresztül írnak a repóba | A workflow alapból nem kap jogot, csak a mentés lépés kap írási jogot, és csak a `state.json`-t commitolja, miután ellenőrizte, hogy érvényes JSON. Amíg a bot a külső adatokat dolgozza fel, **nincs a gépen GitHub-token**. A kézi teszt argumentuma környezeti változóként megy, nem a shell-parancsba illesztve. Pull request nem indítja el a workflow-t, így idegen fork sem fér hozzá a secretekhez. |

## Neked kell beállítani (ez a legfontosabb)

**Fiókok**
- [ ] **Kétlépcsős azonosítás (2FA)** a GitHub-, a Discord- és a Google-fiókodon. Ez véd a legtöbbet.
- [ ] A Discord-szerveren: **Szerverbeállítások → Biztonság → 2FA kötelező moderáláshoz** be.

**Discord bot** (Developer Portal → az alkalmazásod)
- [ ] **Bot → Public Bot: KI.** Így más nem tudja hozzáadni a saját szerveréhez.
- [ ] A bot csak ezt a két jogot kapja meg: **View Channels** és **Read Message History**. Ne kapjon adminisztrátori jogot, ne tudjon üzenetet küldeni, és egyéb jogot se kapjon.
- [ ] Az intentek közül csak a **Message Content Intent** legyen bekapcsolva.
- [ ] A szerveren a botszerep csak a parancscsatornát lássa.

**Webhook**
- [ ] A webhook csak abba az egy csatornába tudjon írni, ahová az értesítők mennek.
- [ ] A webhook címét soha ne illeszd be sehova, ne küldd el senkinek, és ne mutasd stream közben.

**GitHub repó** (Settings)
- [ ] **Actions → General → Workflow permissions: „Read repository contents”** (a workflow magának kéri a szükséges írási jogot).
- [ ] **Actions → General → Actions permissions: „Allow GitHub-created actions”**. Csak a GitHub saját actionjei futhatnak.
- [ ] **Actions → General → Fork pull request workflows: „Require approval for all external contributors”**.
- [ ] **Code security → Secret scanning** és **Push protection** be. Ha véletlenül titkot commitolnál, a GitHub megállít.
- [ ] Ne adj senkinek írási jogot (Collaborators), akiben nem bízol meg 100%-ig. Aki írhat a repóba, az a botot is átírhatja.

**Google API kulcs** (ha használod)
- [ ] A kulcsot korlátozd: **API restrictions → csak a YouTube Data API v3**. Így más szolgáltatásra nem használható.
- [ ] Állíts be napi kvótát vagy költségriasztást. Az ingyenes keret elég, a bot nem fizetős funkciót használ.

## Ha valami kiszivárgott

| Mi szivárgott ki | Teendő |
|---|---|
| Webhook-cím | Discordon: csatorna → Integrációk → Webhookok → a régit **töröld**, csinálj újat, és írd át a `DISCORD_WEBHOOK_URL` secretet. |
| Bot token | Developer Portal → Bot → **Reset Token**, majd írd át a `DISCORD_BOT_TOKEN` secretet. A régi token ezzel azonnal érvénytelen. |
| API kulcs | Google Cloud Console → Credentials → a kulcs **Delete**, majd csinálj újat. |
| GitHub-fiók | Jelszócsere, a 2FA ellenőrzése, **Settings → Sessions** alatt a többi munkamenet kiléptetése, majd az összes secret cseréje. |

Ha a bot gyanúsan viselkedik, gyorsan leállíthatod: **Actions → YouTube ellenőrzés → ⋯ → Disable workflow**,
vagy töröld a webhookot Discordon. A webhook nélkül a bot semmit nem tud küldeni.
