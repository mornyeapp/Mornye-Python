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

Lavoro sul branch `2.3.7`, un commit per voce, non pushato. Chi riprende
parte dalla prima voce senza commit. D1–D3 decise come proposto in §2.

**Decisioni prese strada facendo**
- **Explore dentro la Home in tutti e due gli stili** (scelta dell'utente,
  2026-12-15): come in Music, il feed sta nella Home e la voce Explore
  esce dalla navigazione anche in Modern. Si fa nelle voci 12 e 13.
- Le scene girano solo in `--web` (rispondono al posto del bridge HTTP);
  nella finestra pywebview `?scene=` non fa nulla.

| Voce | Commit | Note |
| --- | --- | --- |
| Piano | `d35811fa` | questo file e la nota in testa a `redesign-plan.md` |
| 1 · baseline per stile | `2294343d` | `capture_gui.py --style music\|modern`, 120 PNG in `tests/visual/baseline/gui/{music,modern}/`; orologio fisso, saluto della Home e orari dei log bloccati: due giri danno gli stessi pixel |
| 2 · scene | `e7ab8ddc` | `js/scenes.js`, caricato da `boot-tail.js` solo con `?scene=`: `library-long`, `scanning`, `queue-errors`, `empty`, `long-names`, `no-covers`; 48 PNG in più (desktop e 375) |
| 3 · parità della navigazione | `6cc7ebb4` | `tests/test_gui_nav_parity.py` (opt-in, `MORNYE_TEST_BROWSER=1`), `xfail` stretto finché la voce 13 non fa una sola lista. Oggi: solo in Music Search, Recently Added, Favorites, New Playlist, Edit Library, aggiornamento; solo in Modern Explore (e Logs e Report a Bug sul telefono) |

**Contatore** (regole con `[data-style=…]` fuori da `css/presets/`):
partenza 1.303 (`music.css` 831, `modern.css` 416, `views/home.css` 50,
`views/player.css` 6).
