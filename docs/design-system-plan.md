# Piano: un design system unico per Music e Modern

Documento di lavoro, scritto il 2026-12-15 sul branch `2.3.7` (dopo
`a9510715`, che ha tolto lo stile Console). Prende il posto delle §2–§4 di
`redesign-plan.md`, costruite attorno al look "Console da studio": il lavoro
già fatto lì (Fasi 0 e 1: contratto del DOM, utility `u-*`, token v2,
screenshot di base) resta la base di partenza.

**Obiettivo:** Music e Modern diventano due *preset* dello stesso insieme di
componenti, come i temi di Flacora (Astryx: componenti scritti una volta,
un tema è solo un insieme di valori). Un bug di layout si corregge una volta
e vale per tutti e due; una voce del menu o una colonna non può esistere in
uno stile e mancare nell'altro.

**Non è in scopo:** framework JS, build step, cambi alle API di
`webapp.py`, la TUI.

---

## 1. Da dove si parte

| Cosa | Oggi |
| --- | --- |
| CSS di base | `css/*.css` + `css/views/*.css`, circa 12.400 righe: è il look Console, su cui poggiano gli altri due |
| Regole solo-Music | 831 in `music.css`, 50 in `views/home.css`, 6 in `views/player.css` |
| Regole solo-Modern | 417 in `modern.css` |
| Token | `tokens.css` (generato da `branding_tokens.py`), più `music-tokens.css` e `modern-tokens.css`, che ridefiniscono a mano i token semantici |
| Struttura diversa per stile | `js/modern.js` sposta nodi per fare la rail e la barra in alto; `mountHomeFeed()` sposta il feed nella Home di Music |
| Residui Console | `legacy.css` (629 righe), barra laterale richiudibile, commenti e testi che parlano del "console look" |
| Rete di sicurezza | `tests/visual/capture_gui.py` (60 PNG), che però fotografa solo il look di base, cioè quello che nessuno vede più; `tests/test_frontend_dom_contract.py` |

**Perché nascono i bug:** ogni stile riscrive le regole dei componenti
invece di cambiarne i valori. Esempi recenti:
- l'intestazione di Songs su due righe: una regola di `player.css`
  annullava quella che nascondeva le colonne di Music;
- la rail di Modern senza Artisti, Album e Playlist;
- lo zoom che sommava due effetti.

---

## 2. Decisioni da prendere prima

- **D1 · Identità di Modern.** Oggi è dichiaratamente una copia
  dell'interfaccia di SpotiFLAC 7.2.2: shell, colori shadcn e font
  monospace. *Proposta:* tenere la rail a icone, che è il suo tratto
  distintivo, ma con token propri di Mornye (signal, raggi, font). Così
  diventa "la variante compatta di Mornye" e non più la copia di un'altra
  app. Coerente con aver tolto la frase su SpotiFLAC.
- **D2 · Font.** Music usa il font di sistema e Modern JetBrains Mono.
  *Proposta:* un solo font per i testi, e il monospace solo per numeri,
  tempi e formati (`24/48`, `ALAC`), in tutti e due gli stili.
- **D3 · Cosa può cambiare tra gli stili.** *Proposta:* solo i valori dei
  token e la variante di shell (sidebar con etichette oppure rail a icone).
  Tutto il resto è condiviso.

---

## 3. Architettura di arrivo

```
branding_tokens.py        ← unica fonte dei token (primitivi + semantici + di componente)
css/tokens.css            ← generato: valori di default
css/presets/music.css     ← solo assegnazioni di token  (ex music-tokens.css)
css/presets/modern.css    ← solo assegnazioni di token  (ex modern-tokens.css)
css/base.css, components.css, views/*.css   ← componenti, scritti una volta
css/shell.css             ← due varianti: [data-shell="sidebar"] e [data-shell="rail"]
```

**Criterio misurabile:** le regole con `[data-style=…]` fuori da
`css/presets/` passano da circa 1.300 a meno di 50, tutte in `shell.css`. Un
test lo impedisce di nuovo, come già succede per gli `style=""` inline.

**Token di componente nuovi**, oltre a colori, spazi e raggi:
`--row-height`, `--cover-size-row`, `--list-header-case`, `--card-radius`,
`--card-border`, `--control-height`, `--nav-width`, `--nav-icon-size`,
`--font-ui`, `--font-figures`, `--page-title-size`.

---

## 4. Fasi

Ogni voce numerata è un commit a sé, verificato con gli screenshot della
Fase 0.

### Fase 0 · Rete di sicurezza (nessun cambio visibile)
1. `capture_gui.py` impara `--style music|modern`. Le baseline diventano
   10 viste × 3 larghezze × scuro/chiaro × 2 stili = 120 PNG, e quelle del
   look Console vengono buttate.
2. **Scene**, come in Flacora: pagina di sviluppo `?scene=<nome>` con dati
   finti e stabili (libreria lunga, scansione in corso, coda con errori,
   tutto vuoto, nomi lunghissimi, nessuna copertina). Lo script le cattura
   insieme alle viste.
3. Test di parità della navigazione: ogni pagina raggiungibile in uno stile
   lo è anche nell'altro.

### Fase 1 · Token unificati
4. Inventario di `music.css` e `modern.css`: per ogni regola, è un *valore*
   (colore, spazio, raggio, font, dimensione) o una *struttura* (layout,
   visibilità, ordine)? Il risultato va in tabella, in fondo a questo file.
5. Token di componente in `branding_tokens.py` → `tokens.css`, con il test
   di parità Python ↔ CSS e quello di contrasto AA estesi ai nuovi nomi.
6. `music-tokens.css` e `modern-tokens.css` diventano `css/presets/*.css`:
   solo assegnazioni, nessun selettore di componente. Si applicano le
   decisioni D1 e D2.

### Fase 2 · Componenti scritti una volta
Per ognuno: il componente legge solo token, e le regole corrispondenti
spariscono da `music.css` e `modern.css`.

7. Bottoni, input, select, chip, segmented control.
8. **Lista tracce** (Songs, album, playlist, History): una griglia sola con
   colonne dichiarate in un unico posto. L'intestazione è generata dalle
   stesse colonne, così non può più disallinearsi. Le colonne opzionali
   (anno, data, album) si accendono con un attributo, non con regole per
   stile.
9. Card, intestazioni di pagina, sezioni, la scheda libreria con la barra
   di scansione.
10. Modali, toast, stati vuoti, skeleton al posto dei testi tipo
    "Scanning…".
11. Player bar e Now Playing.
12. Home (feed e sezioni): `mountHomeFeed()` smette di spostare nodi, e il
    feed ha un posto fisso nel markup.

### Fase 3 · Shell
13. Le voci di navigazione nascono da una sola lista in JS (pagina, icona,
    etichetta, visibilità da "Edit Library"), da cui si generano sia la
    sidebar sia la rail.
14. `[data-shell]` in `shell.css` con due varianti. `modern.js` non sposta
    più nodi: la barra Back/Forward/Reload e i pulsanti finestra diventano
    markup fisso, mostrato solo nella variante rail.
15. Pulizia della roba Console: `legacy.css`, barra richiudibile
    (`toggleSidebar`, `sb-collapse`, `mornye-sidebar`), commenti e testi
    sul "console look", e la parte di `music.css`/`modern.css` rimasta
    vuota.

### Fase 4 · Rifinitura
16. Movimento: transizioni brevi e coerenti (token `motion-*`), rispettando
    `prefers-reduced-motion`.
17. Focus visibile e navigazione da tastiera su sidebar, rail, liste e
    modali.
18. `docs/styleguide.html`: tutti i componenti × 2 stili × scuro/chiaro, da
    usare come banco di prova.

### Fase 5 · Verifica
19. Confronto visivo completo (120 PNG + scene) e contrasto AA per tutti e
    due i preset.
20. pywebview su macOS, Windows e Linux; `--web` in Docker; PWA su
    telefono; zoom 80–120%.

---

## 5. Rischi

- **Volume:** 1.300 regole sono tante. Si va per componente, e ogni commit
  toglie regole senza aggiungerne: il contatore del criterio misurabile
  mostra l'avanzamento.
- **Specificità:** oggi le regole di Music vincono perché sono più
  specifiche. Togliendole può riaffiorare una regola Console dimenticata.
  Si usano `@layer` (base < componenti < preset < shell) per non dipendere
  dalla specificità.
- **Contratto DOM:** gli `id` e gli handler che `app.js` usa non cambiano.
  `test_frontend_dom_contract.py` resta il guardiano.
- **Utenti esistenti:** le preferenze salvate (`mornye-style`,
  `mornye-density`, accento) continuano a valere, e i nomi dei valori non
  cambiano.

## 6. Ordine consigliato

Fase 0 completa, poi la voce 8 (lista tracce, dove sono nati gli ultimi
bug), poi il resto della Fase 2, poi Fasi 3, 4 e 5. D1–D3 vanno decise prima
della voce 6.

---

## Stato (aggiornato a ogni voce)

Lavoro sul branch `2.3.7`, un commit per voce, non pushato. Tutte le voci
1–20 sono fatte (2026-12-15); restano le verifiche elencate alla voce 20. D1–D3 decise come proposto in §2.

**Decisioni prese strada facendo**
- **Explore dentro la Home in tutti e due gli stili** (scelta dell'utente,
  2026-12-15): come in Music, il feed sta nella Home e la voce Explore
  esce dalla navigazione anche in Modern. Si fa nelle voci 12 e 13.
- **La griglia Tools di Modern va in tutti e due gli stili**, e così il
  pannello laterale, le copertine in Coda/History e lo scaffale "Recent
  fetches" che oggi ha solo Music (scelte dell'utente, 2026-12-15).
- **Music è il riferimento dei componenti:** con Console tolto le sue
  regole sono già il disegno; diventano le regole condivise e Modern ne
  cambia solo i valori (vedi l'inventario in fondo).
- Le scene girano solo in `--web` (rispondono al posto del bridge HTTP);
  nella finestra pywebview `?scene=` non fa nulla.

| Voce | Commit | Note |
| --- | --- | --- |
| Piano | `d35811fa` | questo file e la nota in testa a `redesign-plan.md` |
| 1 · baseline per stile | `2294343d` | `capture_gui.py --style music\|modern`, 120 PNG in `tests/visual/baseline/gui/{music,modern}/`; orologio fisso, saluto della Home e orari dei log bloccati: due giri danno gli stessi pixel |
| 2 · scene | `e7ab8ddc` | `js/scenes.js`, caricato da `boot-tail.js` solo con `?scene=`: `library-long`, `scanning`, `queue-errors`, `empty`, `long-names`, `no-covers`; 48 PNG in più (desktop e 375) |
| 3 · parità della navigazione | `6cc7ebb4` | `tests/test_gui_nav_parity.py` (opt-in, `MORNYE_TEST_BROWSER=1`), `xfail` stretto finché la voce 13 non fa una sola lista. Oggi: solo in Music Search, Recently Added, Favorites, New Playlist, Edit Library, aggiornamento; solo in Modern Explore (e Logs e Report a Bug sul telefono) |
| Fase 0 | `fb52bcd8` | suite intera verde (3885 passati, 383 saltati, 8:23); `ruff check .` pulito; `ruff format --check .` segnala 27 file già non formattati prima di questo lavoro (non toccati) |
| 4 · inventario | `12894bf8` | tabella in fondo al file |
| 5 · token di componente | `ddbb9be8` | `V2_COMPONENT` in `branding_tokens.py` → `tokens.css`; test in `test_brand_tokens_v2.py` |
| 6 · preset | `2ea74105` | `css/presets/{music,modern}.css`, solo token; Modern sui token di Mornye, non più una copia di SpotiFLAC. Le rinomine e la baseline Modern rinnovata sono finite per sbaglio nel commit `8eb48335` dell'altra sessione (indice git condiviso): storia non riscritta |
| font | `42ffc1e8` | `--font-ui` è Figtree (aggiunto in `2a9acb68` dall'altra sessione), poi lo stack di sistema; anche i titoli di Music. Baseline di tutti e due gli stili rinnovate |
| 7 · controlli | `93babb4d` | `css/components/controls.css`: bottoni, campi, select, segmented, tab, switch, campi delle toolbar, tolti da `music.css` e da `modern.css`. Music identica (stile calcolato uguale in ogni vista e scena; pixel entro la tolleranza). Modern: bottoni, campi e tab ora quelli di Music con i token di Modern (altezza 36, angoli 8px via `--radius-pill`), icone delle tab nascoste come in Music |
| 8 · lista tracce | `15fb465a` | `css/components/tracklist.css`: la tabella di Songs (con il suo flusso di pagina), le righe di album e playlist, le liste di Coda e History. Le colonne stanno solo in `LIB_SONG_COLS` (`js/library.js`), da cui escono la griglia, `data-song-cols` e ora anche l'intestazione (`libSongHeadHtml`, prima scritta a mano in `index.html`). Righe, copertine e maiuscole dell'intestazione dai token (`--row-height`, `--cover-size-row`, `--list-header-case`). D2: tempi, formati, anni, date, dimensioni in `--font-figures` in tutti e due gli stili (unico cambio di Music). Tolti `mo-thead` (`js/modern.js`) e le tabelle di Modern: Coda e History sono le liste di Music. Copertine di History in tutti e due gli stili (scelta dell'utente). Nuova scena `history` |
| browser | `05323f2f` | Chrome è sparito da `/Applications`: `capture_gui.py` e il test di parità accettano `MORNYE_CAPTURE_BROWSER` (percorso di un Chromium). Baseline rifatte da `39af96cc` con Chrome for Testing di Playwright (`chromium-1255`), due giri identici; da qui le baseline valgono solo con quel browser. Il Chromium scaricato va tolto a fine lavoro (richiesta dell'utente): chi riprende con Chrome rifà le baseline dall'ultimo commit |
| font, offline | `39af96cc` | `--font-figures` col monospace di sistema prima (come Flacora), JetBrains Mono dietro; `sw.js` elenca preset, componenti, `music.css`, `modern.css`, `js/modern.js` e i font, cache `v29`; test in `test_webapp_pwa.py` che tiene la lista allineata a `boot-head.js`/`boot-tail.js` |
| 9 · pagine | `27fa27e2` | `css/components/pages.css`: intestazioni di pagina, sezioni, card, barra libreria e scansione, e le pagine fatte di questi (Impostazioni, Coda, History, Libreria, Fix Local Files, Stats, Following, artista, album). 323 regole fuori da `music.css`, 60 fuori da `modern.css`. Music identica salvo Fix Local Files, dove ora c'è la griglia Tools (scelta dell'utente: in tutti e due gli stili), su token di card condivisi e colori `--tile-*` in `accents.css`; i bottoni duplicati Find duplicates / Edit history lasciano il posto alle card. In Modern resta solo il titolo "Tools" (`.mo-alt`, da rivedere con la navigazione, voce 13). Risolto anche lo schiacciamento dei campi in Modern (Fix Local Files, Following): `.s-row` in colonna era una regola di Modern, ora tolta |
| 10 · feedback | `17ac01e2` | `css/components/feedback.css`: stati vuoti (centrati e compatti in Coda), menu d'azione, e scheletri (`skeletonHTML` in `js/queue.js`) al posto di "Scanning…"/"Loading…" nella lista Libreria, nel profilo d'ascolto, in Following e in Stats; con movimento ridotto niente animazione. 15 regole fuori da `music.css`, 31 fuori da `modern.css` (dialoghi, toast, stati vuoti, chiusure): dialoghi e toast di Modern ora sono quelli di base condivisi, come in Music. Music identica |
| Impostazioni | `bab50120` | Scelta dell'utente: la pagina Impostazioni di Modern in tutti e due gli stili. Due colonne divise da una riga sottile (solo dove ciascuna ha 340px: una sola accanto alla barra di Music o su telefono), niente pannelli, interruttore a sinistra dell'etichetta, menu e campi sotto. Le regole stanno in `pages.css` sotto `#view-settings`: quelle vecchie di Modern valevano per ogni `.s-row` e schiacciavano i campi altrove. Resta diverso il selettore d'accento (pallini in Music, menu in Modern), da riprendere con i comportamenti per stile |
| 11 · player | `dc69b026` | `css/components/player.css`: barra del player, barra dei download e Now Playing. Scelta dell'utente: le pillole flottanti di Music in tutti e due gli stili (Modern perde la barra agganciata in fondo e il bottone play pieno). Le pillole si centrano a destra della navigazione con `--rail-w`, che in Modern vale 56px (una regola di shell). 96 regole fuori da `music.css`, 25 fuori da `modern.css`. Music identica |
| 12 · Home | `e66d5bc3` | `css/components/home.css` (più `views/home.css` riscritto sul posto con `html:root`): saluto, barra di fetch, feed di Explore, scaffali personali, Recent fetches. Il feed e il suo selettore hanno un posto fisso nel markup (`#explore-feed` in `#recent-wrap`, `#explore-source` in `#m-feed-slot`): `mountHomeFeed()` non sposta più nodi e tiene solo la parte di shell (versione, Explore fuori dalla navigazione). Scelta dell'utente: Explore dentro Home in tutti e due gli stili; `switchView('explore')` porta a Home, quindi niente più toast "Failed to load explore feed" quando si apriva Explore (il feed lo dice nel suo stato d'errore). Modern perde la testata centrata "Mornye" (hero). 156 regole fuori da `music.css`/`views/home.css`, 38 fuori da `modern.css`. Music identica. Già rotto prima e non toccato: `tests/test_gui_prefetched_selection.py::test_composer_and_disc_come_from_the_cache_without_a_request` (fallisce anche a `27fa27e2`) |
| 13 · navigazione | `57c21aa3` | Scelta di giudizio: la lista unica c'è già ed è il markup di `#sidebar` in `index.html`, che entrambe le shell disegnano (sidebar con etichette in Music, rail a icone in Modern, barra in basso sul telefono). Generarla da JS avrebbe solo spostato id e handler fuori dall'HTML. Tolto ciò che la duplicava: le 14 regole `order` di Modern (l'ordine di SpotiFLAC) e il filtro che nascondeva Recently Added e Favorite Songs. Ora la rail ha le stesse voci nello stesso ordine della sidebar, con All Playlists al posto del titolo Playlists come nella sidebar stretta di Music; icone fino a 17 righe. Sul telefono la differenza su Logs e Report a Bug è chiusa nella voce 14 |
| 14 · shell | `601c7e8c` | `css/shell.css` al posto di `music.css` e `modern.css`: `[data-shell="sidebar"]` (Music) e `[data-shell="rail"]` (Modern), messo accanto a `data-style` da `boot-head.js` prima del primo paint e da `applyStyle`. Le regole sono quelle di prima con il selettore rinominato, stesso peso: Music identica pixel per pixel. Prima dello spostamento, ciò che non era shell è diventato condiviso (scheda album, margini di pagina, pallini dell'accento, transizioni del colore dalla copertina) o è sparito da Modern (pagina Logs, titoli, padding 32px delle viste, Home stretta a 960px da vuota con `data-mo-wide`, titolo "Tools", `::selection`). Sul telefono le due shell sono la stessa barra in basso: le sue regole valgono per tutte e due (`html[data-shell]`). La barra della rail (Back, Forward, Reload, pulsanti finestra) è markup fisso in `#titlebar`, nascosto fuori dalla rail; `nav-history.js` aggiorna le due coppie Back/Forward insieme; `js/modern.js` non c'è più: la griglia Tools sta in `js/tools-grid.js`. Cache offline `v30`. Nuovi test: nessuna regola `[data-style=…]` fuori da `css/presets/`, e ogni regola di `shell.css` sotto una shell. Inventario DOM rigenerato: aggiunto solo `sidebar` |
| 15 · pulizia Console | `b42a4b84` | Via la barra richiudibile: `toggleSidebar`, il pulsante `sb-collapse`, il comando della palette "Collapse or expand the sidebar", la sincronizzazione all'avvio e 34 regole `body.sidebar-collapsed`/`.sb-collapse` (`layout.css`, `shell.css`); `applyStyle` toglie una volta la vecchia chiave `mornye-sidebar`. Commenti e testi sul "console look" riscritti (il CSS di base resta la base dei due stili). `legacy.css` e `layout.css` controllati in cerca di regole che non possono più corrispondere a niente (classi e id assenti da markup e script): nessuna. Fuori di lì tolte le poche morte (`.truncate`, i vecchi `.skeleton`, `.pl-grid-sec`). Scelta di giudizio: non potato ciò che è sempre sovrascritto, perché serve un'analisi per stato e il guadagno è solo di peso. 176 immagini identiche |
| 16 · movimento | `887f0084` | 32 dichiarazioni `transition` con tempi scritti a mano (0,12–0,3 s) ora leggono `var(--motion)`/`var(--motion-fast)` su `var(--ease)` (script ripetibile, test `test_state_transitions_read_the_motion_tokens`). Restano sui loro tempi, per scelta e scritto in `feedback.css`: ciò che gira in loop, lo sfondo di Now Playing e le righe del testo, la comparsa del loader. Via il blocco "Folding the sidebar" di `layout.css` (transizioni da 240 ms e l'eccezione sotto Reduce Motion), rimasto senza scopo dopo la voce 15. Reduce Motion: un solo blocco globale (`feedback.css`); gli `scrollIntoView` smooth di Albums e Search passano da `scrollBehavior()`. Verificato in Chrome: 80 ms con movimento, 0 s e scroll istantaneo con Reduce Motion. 176 immagini identiche |
| 17 · focus e tastiera | `56e4664c` | Audit in Chrome: Tab su ogni vista (Home, Queue, History, Fix Local Files, Settings, Stats, Following, Logs, Library) × 2 stili × scuro/chiaro, 1.370 fermate. Prima: i campi cerca di Queue e Settings senza segno di focus (la regola `html:root .tb-field` pesava più del `:focus-within` delle viste, e `.s-search` di Settings non ha bordo), già così in Music prima di questo lavoro. Ora campi e riquadri dei campi si accendono nel colore del segnale (`controls.css`); dopo: 0 fermate senza focus visibile. Le finestre `.api-modal` hanno un solo strato da tastiera (`keynav.js`): il focus entra, Tab resta dentro, Escape chiude come un clic fuori (l'azione dello sfondo; il login resta aperto), il focus torna a chi l'aveva; provato su 5 finestre nei due stili. Sidebar, rail e liste avevano già le frecce (`keynav.js`). 176 immagini identiche |
| 18 · styleguide | `0100f296` | `docs/styleguide.html` rifatto: carica gli stessi fogli di `boot-head.js`, nello stesso ordine, e mostra il markup vero dell'app (frammenti di `index.html` senza gestori: token letti dal vivo, tipografia, pulsanti, controlli segmentati, Settings con interruttori e campi, skeleton e stato vuoto, toast, finestra, barra del player, sidebar/rail). Aperto da disco mostra 4 riquadri (Music/Modern × scuro/chiaro); `?style=…&theme=…` ne apre uno. Lo genera `tools/build_styleguide.py`; il test `test_styleguide_is_current_and_loads_the_apps_sheets` controlla che sia aggiornato e che i fogli coincidano. Via `css/base.css` e `css/components.css`: l'app non li caricava, li usava solo il vecchio styleguide (il look Console). Verificato in Chrome: nessun errore, i 4 riquadri leggibili |
| 19 · verifica visiva e AA | `18e31690` | **Contrasto**, misurato in Chrome sui token resi (2 stili × scuro/chiaro × 9 accenti, 14 coppie ciascuno): Modern a posto; in Music il rosso proprio non passava (bianco su `--signal` #fa2d48 3,79; bianco sulla riga attiva della sidebar #ea3440 4,15; `--signal-text` su `--raised` 4,12; `--error` su `--surface` 4,16). Scelta di giudizio, la variazione minima che tiene la tinta: `--signal` #ed0624, `--m-nav-active` #e81f2c, `--signal-text` scuro #ff5f79, `--error` scuro #ff635a; #fa2d48 resta per bordi e anelli (`--signal-strong`, 3:1). Dopo: 0 coppie sotto soglia; test `test_music_preset_meets_aa`. (`--on-signal` non è usato da nessun foglio: escluso.) **Telefono**: le schede della libreria si accavallavano ai numeri (nota sopra); ora una riga di schede più larga del telefono scorre di lato, ogni scheda alla sua larghezza (`controls.css`), anche Queue, History, Stats. **Zoom** 80–120%: 2 stili × 5 passi × 2 finestre × 9 viste, nessuna vista che sborda di lato. **Confronto visivo**: cambiate solo le immagini attese (i rossi di Music, 86; le schede sul telefono, 16 di Modern), riviste a occhio; tutti i pixel cambiati nei rossi erano rossi nella baseline. Baseline aggiornate (102) |
| 20 · piattaforme | voce 20 | **macOS, pywebview** (WebKit): la finestra nativa avviata con una cartella home usa e getta parte senza errori e mostra Music com'era in Chrome (sidebar, barra del player a pillola, Explore nella Home, i rossi della voce 19); Modern non visto nella finestra nativa: lo stile vive solo nello storage della web view, cambiarlo vuol dire guidare la finestra. **Non verificati qui**: pywebview su Windows (WebView2) e Linux (WebKitGTK), `--web` in Docker (Docker non è installato su questa macchina), la PWA su un telefono vero. Sostituti fatti: Chrome per `--web` a 375/768/1280 px, zoom 80–120% (voce 19). La barra con indietro/avanti/ricarica della rail (voce 14) chiama `pyWin` per i tasti della finestra: provata solo nel browser. Suite completa a fine fase 5: 3.929 passati, 0 falliti; ruff pulito |

**Note di metodo**
- I cascade layer previsti in §5 non servono, per ora: le regole condivise
  stanno in fogli senza layer, caricati dopo i preset e prima di
  `music.css`/`modern.css`, e aprono con `html:root`, che pesa quanto
  `html[data-style="music"]`. Così battono le stesse regole di base che
  battevano prima e Music non cambia di un pixel. Provato il contrario
  (`@layer base` sui vecchi fogli): fa riaffiorare decine di
  dichiarazioni di Music oggi sconfitte, cioè cambia Music. `html:root`
  si toglie da una regola quando la regola di base sotto sparisce (voce 15).
- Con Figtree due catture dello stesso albero differiscono di qualche
  pixel di anti-aliasing: `--compare` già li ignora (soglia 16/255, 20
  pixel).
- Visto nella baseline di Music, già prima di questo lavoro: sul telefono
  le schede della libreria (Songs 2000, Albums 197…) si accavallano con i
  loro numeri. Da controllare nella voce 19.
- (Risolto nella voce 9) in Modern `.s-row` in colonna schiacciava i campi
  con `flex: 1` (Fix Local Files, Following).

**Contatore** (regole con `[data-style=…]` fuori da `css/presets/`):
partenza 1.303 (`music.css` 831, `modern.css` 416, `views/home.css` 50,
`views/player.css` 6).
Dopo la voce 7: 1.103 (`music.css` 740, `modern.css` 307, `views/home.css`
50, `views/player.css` 6).
Dopo la voce 8: 954 (`music.css` 633, `modern.css` 265, `views/home.css` 50,
`views/player.css` 6).
Dopo la voce 9: 515 (`music.css` 286, `modern.css` 173, `views/home.css` 50,
`views/player.css` 6).
Dopo la voce 11: 340 (`music.css` 165, `modern.css` 119, `views/home.css` 50,
`views/player.css` 6).
Dopo la voce 12: 173 (`music.css` 89, `modern.css` 77, `views/home.css` 1,
`views/player.css` 6).
Dopo la voce 14: **0** regole `[data-style=…]` fuori da `css/presets/` (test
`test_no_style_rules_outside_the_presets`). Quello che resta diverso sta in
`css/shell.css`: 93 regole, 56 della sidebar, 29 della rail, 7 della barra
del telefono comuni alle due, 1 che nasconde la barra della rail altrove.
Dopo la voce 15: `css/shell.css` scende a 87 regole (50 della sidebar), via
quelle della sidebar richiusa.

---

## Inventario (voce 4)

Fatto con un parser minimo dei due fogli (regole = blocchi; le cifre di §1
contano invece i selettori con `[data-style]`, separati da virgola).
Una dichiarazione è **di valore** se cambia colore, spazio, raggio, font,
dimensione, ombra, opacità o transizione; **di struttura** se cambia
layout, visibilità o ordine (`display`, `order`, `grid-*`, `flex*`,
`position`, `overflow`, `content`…).

**Come si legge la colonna "Strada".** Con D3 e Console tolto, le regole di
`music.css` sono già il disegno dei componenti: diventano le regole
condivise, e i loro valori che in Modern cambiano passano a leggere un
token. Le regole di `modern.css` non sopravvivono come regole: i valori
diventano assegnazioni in `css/presets/modern.css`, la rail va in
`shell.css`, la struttura propria di Modern (tabelle a righe con
intestazione, card shadcn, Home sua) lascia il posto a quella condivisa.
Le due cose che esistevano in un solo stile e che l'utente ha voluto in
tutti e due: la griglia **Tools** di Modern, e il pannello laterale, le
copertine in Coda/History e lo scaffale "Recent fetches" di Music.

**Cosa conta davvero tra i due stili** (struttura di Modern che non è
shell): le colonne della tabella Coda/History (`mo-thead`, ordine e
`grid-template-columns`), i titoli delle pagine più piccoli, i campi da
36px, le card con bordo. Diventano: intestazione generata dalle colonne
(voce 8), `--page-title-size`, `--control-height`, `--card-border`.

#### `music.css`

| Sezione | Regole | Dichiarazioni di valore | Di struttura | Strada |
| --- | ---: | ---: | ---: | --- |
| Page & sidebar | 32 | 116 | 7 | componenti (nav) + `shell.css` sidebar |
| Home: title, fetch field, recommendations | 29 | 62 | 6 | componenti condivisi: Music è il riferimento |
| Album page (a fetch result) | 21 | 61 | 3 | componenti condivisi: Music è il riferimento |
| Player: a floating pill over the page | 17 | 42 | 10 | componenti condivisi: Music è il riferimento |
| Now playing | 4 | 5 | 0 | componenti condivisi: Music è il riferimento |
| Settings: grouped rows on a rounded panel | 16 | 54 | 3 | componenti condivisi: Music è il riferimento |
| Lists in Queue, History and the Library | 3 | 3 | 0 | componenti condivisi: Music è il riferimento |
| Parity with the mockup (docs/mocks/music-style/) | 117 | 252 | 151 | componenti condivisi: Music è il riferimento |
| The other pages (docs/mocks/music-style/) | 34 | 73 | 24 | componenti condivisi: Music è il riferimento |
| History: title & artist, album, format, size, time, remove | 17 | 22 | 24 | componenti condivisi: Music è il riferimento |
| Queue: the numbers as tiles, the missing tracks as a banner, | 42 | 97 | 26 | componenti condivisi: Music è il riferimento |
| Library (Songs, Albums, Artists, Playlists) | 34 | 78 | 3 | componenti condivisi: Music è il riferimento |
| Fix Local Files | 22 | 59 | 7 | componenti condivisi: Music è il riferimento |
| Stats: tiles with the label on top, the rankings as cards tw | 17 | 46 | 16 | componenti condivisi: Music è il riferimento |
| Following | 59 | 100 | 44 | componenti condivisi: Music è il riferimento |
| Settings › Status, like the mockup | 28 | 72 | 15 | componenti condivisi: Music è il riferimento |
| Settings › Extensions, like the mockup | 15 | 41 | 10 | componenti condivisi: Music è il riferimento |
| Now Playing, like the mockup | 32 | 70 | 26 | componenti condivisi: Music è il riferimento |
| Player pill, like the mockup | 14 | 28 | 6 | componenti condivisi: Music è il riferimento |
| Action menus, music look: a frosted rounded panel | 13 | 30 | 3 | componenti condivisi: Music è il riferimento |
| Artist page, as a music app shows one | 42 | 76 | 20 | componenti condivisi: Music è il riferimento |
| Artist tint | 5 | 5 | 0 | componenti condivisi: Music è il riferimento |
| Songs, as docs/mocks/music-style/ draws it | 44 | 45 | 59 | componenti condivisi: Music è il riferimento |
| Phone (--web, ≤700px) | 38 | 47 | 20 | componenti, nelle `@media` dei fogli di vista |
| Colour from the cover (js/art-tint.js, css/views/player.css) | 2 | 2 | 0 | componenti condivisi: Music è il riferimento |
| FLACintosh: the same window as the macOS player | 43 | 99 | 7 | componenti (Now Playing, voce 11) |
| **Totale** | 740 | 1585 | 490 | |


#### `modern.css`

| Sezione | Regole | Dichiarazioni di valore | Di struttura | Strada |
| --- | ---: | ---: | ---: | --- |
| Shell | 48 | 97 | 62 | `shell.css` `[data-shell="rail"]` (voce 14) |
| Primitives | 55 | 186 | 62 | token: `--control-height`, raggi, `--font-ui` (voce 7) |
| Home | 56 | 180 | 52 | tolto: Home condivisa (voce 12, Explore nella Home) |
| Shell, Mornye's own parts | 19 | 50 | 12 | `shell.css` `[data-shell="rail"]` (voce 14) |
| Queue and History: the tables | 54 | 148 | 61 | intestazione condivisa della lista (voce 8) |
| Settings | 32 | 89 | 34 | token di sezione e riga (voce 9) |
| Tools (Fix Local Files) | 23 | 44 | 20 | griglia Tools condivisa (voce 9, scelta dell'utente) |
| Logs | 11 | 41 | 14 | token (voce 9) |
| Stats | 2 | 5 | 0 | token (voce 9) |
| Dialogs | 9 | 33 | 1 | token di modale (voce 10) |
| Toasts (Sonner, as SpotiFLAC uses) | 11 | 21 | 4 | token di toast (voce 10) |
| Remaining pages: cards and lists as shadcn Cards | 2 | 6 | 0 | `--card-radius`, `--card-border` (voce 9) |
| Phone (web mode, ≤700px) | 13 | 4 | 15 | `shell.css` (barra del telefono condivisa) |
| **Totale** | 335 | 904 | 337 | |
