# Piano: Mornye Link alla pari con l'app, poi l'hub senza schermo (issue #1030)

Riferimento upstream: `mornyeapp/Mornye` al commit `4907776` (1 dicembre 2026).
L'host Link lì è in due pezzi: il crate Rust `rust_backend/crates/link` (TLS,
abbinamento, socket, `/rest`, upload) e la parte Dart in `lib/services/link/`
(circa 29k righe), a cui Rust inoltra ogni op che non conosce. Qui il ruolo di
entrambi lo fa `link_server.py`, con `webapi/link.py` e `core/connect/link_*.py`.

## Stato dei lavori (aggiornato al 2 dicembre 2026)

Per riprendere in un'altra sessione: leggere questa sezione, poi `git status`
e `git log` sul branch `2.3.1`.

### Fatto: fasi 9.1 e 9.2

Committate sul branch `2.3.1`: `4a1164d7` (codice e documentazione del
server senza schermo), `65db566f` (questo piano), `92eb56ab` (fase 6),
`35c61e94` (fase 7), `6b4b2ccf` (fase 8) e `84f57652` (op Subsonic).
`33d9b66c` aggiunge il dispatch Web dell'evento di rimozione telefono.
`e4b6de91` rende testabile la selezione di `MORNYE_LINK_ACCOUNT`.
Fase 9.5 lato server: `e43c2f07` (indirizzo pubblico in passthrough),
`7278d8ab` (proxy fidato e sicurezza) e `c0be0723` (annuncio TLS pubblico
sperimentale). Nessun trailer co-autored.

**9.1, Link configurato dall'ambiente**: `mornye/core/link_env.py` (`link_env()`
→ `LinkEnv`).

| Variabile | Effetto | Dove si applica |
|---|---|---|
| `MORNYE_LINK` | `1` avvia Link e accende l'interruttore salvato; `0` non lo avvia (senza toccare il salvato); vuota: decide l'interruttore | `api_mixins/link.py` `_link_autostart` |
| `MORNYE_LINK_NAME` | nome mostrato al telefono (max 80 caratteri) | `link_server.get_link_server` → `LinkServer(name=)` |
| `MORNYE_LINK_PORT` | unica porta: se è occupata, errore, nessun ripiego | `LinkServer(port=)` → `bind_listener(fixed=)` |
| `MORNYE_LINK_BIND` | un solo indirizzo IP (aggiunta rispetto al piano) | `LinkServer(bind=)`; `status()["addresses"]` mostra solo quello |
| `MORNYE_LINK_ACCOUNT` | in `--web-multiuser`, l'account dei telefoni; se non esiste, avviso una volta e si usa il primo admin | `webapp.py` `link_connect_owner` |
| `MORNYE_LINK_PUBLIC_URL` | indirizzo pubblico `host[:porta]` o `https://host[:porta]`, mostrato accanto agli indirizzi locali; non configura DNS o NAT | status, CLI, GUI e log di `LinkServer` |
| `MORNYE_LINK_TRUSTED_PROXY` | IP/CIDR separati da virgola; solo questi socket peer possono fornire header inoltrati | middleware Link |
| `MORNYE_LINK_PLAIN_HTTP` | `1` abilita HTTP solo se è configurato un proxy fidato; ogni altro peer viene rifiutato | listener e middleware Link |
| `MORNYE_LINK_PUBLIC_TLS` | flag provvisorio per `public.url`/`public.tls` in `info` e `welcome`; richiede un URL esplicito `https://` | `LinkServer.announce`; disattivato per default e non in `FEATURES` |

Valori non validi: avviso nel log e variabile ignorata. Nessun file di
configurazione dedicato: le chiavi arrivano da `.env`, `env_file` di Docker
o `EnvironmentFile` di systemd (deciso così, non c'è un file di config di
`--web` da leggere).

**9.2, abbinamento senza schermo**:

- PIN nel log (INFO) a ogni apertura della finestra (`LinkServer.begin_pairing`),
  con il codice del certificato; all'avvio una riga con nome, porta e
  certificato; ogni `pair/request` scrive nel log `mornye link allow <id>`.
- CLI `mornye link status|pair [--cancel]|devices|revoke <id o nome>|allow <id>|deny <id>`,
  con `--json` prima del comando: `mornye/tools/link_cli.py`. Instradato in
  `launcher.main()` quando `argv[1] == "link"`, prima di banner, controllo
  aggiornamenti ed estensioni. Codici di uscita: 0 ok, 1 errore, 2 Link non
  attivo, 3 non trovato.
- Canale verso il processo in esecuzione: route `/mornye/local/{status,pair,pair/end,revoke,answer}`
  sulla porta Link (`webapi/link.py`), con header `X-Mornye-Control`, accettate
  solo da loopback o dall'indirizzo di `MORNYE_LINK_BIND`
  (`LinkServer.control_allowed`). Token, host, porta e fingerprint in
  `<data>/link/control.json` (0600), riscritto con un token nuovo a ogni avvio e
  cancellato da `stop()`. Il CLI verifica il fingerprint del certificato prima
  di mandare il token. Documentato in `docs/architecture/link-protocol.md`.
- `devices` con Link spento legge `devices.json` così com'è (mai le chiavi).
- Dopo un kill, `control.json` resta sul disco: il CLI risponde "not answering…
  Is Mornye still running?" (uscita 2). Accettato così.

**Altre modifiche fatte lungo la strada**:

- `core/link.py`: l'id di `PairRequest` è ora `secrets.token_hex(12)`. Prima era
  `token_urlsafe` e poteva cominciare con `-`, che argparse leggeva come
  un'opzione.

**Documentazione**: `docs/guide/player.md` (sezione "Mornye Link on a server
with no screen"), `docs/guide/docker.md` (righe `MORNYE_LINK*` fra le variabili),
`.env.example`, `CHANGELOG.md` (Unreleased › Added), `link-protocol.md`.

**Verifica**: `tests/test_link_headless.py` (25 test) e
`tests/test_link*.py` + `tests/test_web*.py` (292 test) passano. La suite
completa è stata già lanciata dall'utente. Prova dal vivo fatta:
`mornye --web` con `MORNYE_LINK=1`, porta e nome fissi, poi `mornye link pair`,
`status`, `devices`, `revoke`, `pair --cancel` da un altro terminale.

`MORNYE_LINK_ACCOUNT` è testata per account esistente e mancante; il secondo
caso controlla un solo avviso e il fallback al primo admin.

### Fatto: fase 0 (fondamenta)

- Router `LinkHostRouter` con registrazione per path/metodo e namespace,
  errori fuori protocollo come `unavailable`.
- Journal SQLite riusabile con id casuale per database, sequenza, coalescing,
  tombstone, conflitti per `updatedMs` e `origin`, pagine e trigger SQL.
- Catalogo/resoluzione: `core/connect/resolver.py` aveva già l'ordine upstream
  per `songId`, ISRC, chiavi di match, chiavi loose e file ricevuti; coperto dai
  test esistenti.
- Client Link finto per PIN, richieste bearer e WebSocket in
  `tests/link_conformance/client.py`, con fixture JSON del protocollo.
- `tools/check_link_upstream_drift.py` confronta i contratti col riferimento
  upstream `4907776`.
- Verifica: 58 test Link mirati passano; lo script di deriva non trova
  cambiamenti upstream.

### Fatto: fase 1 (raccolte)

- `GET/POST collections` con cursori, paging, esclusione dell'autore,
  tombstone e conflitto LWW (`updatedMs`, poi `origin`); frame
  `collections.changed`.
- Journal separato per account, con identità e sequenza comuni. Preferiti e
  playlist del Player aggiornano il journal; i dati iniziali vengono seminati
  alla prima lettura Link.
- Le modifiche Link aggiornano preferiti e playlist Player quando la traccia
  è disponibile. Wishlist, artisti e tracce non presenti in libreria restano
  conservati per gli altri dispositivi.
- Le operazioni Subsonic dei dispositivi abbinati usano le tabelle Player per
  stelle e playlist; gli accessi Subsonic non abbinati mantengono il proprio
  archivio.
- Copertine playlist: si conservano soltanto URL HTTP(S) esterni, senza host
  loopback.
- Verifica mirata: 89 test Link, Player playlist e Subsonic passano; Ruff e
  `git diff --check` passano. La suite completa era già stata lanciata
  dall'utente.

### Fatto: fase 2 (cronologia di ascolto)

- `GET/POST history` usa cursori e pagine da 500 eventi. Conserva i totali
  progressivi per autore, giorno e chiave del brano; applica soltanto la
  crescita ricevuta e la conta sul brano locale se titolo e artista
  coincidono.
- Seed dello storico presente al primo sync; trigger sulle nuove righe e
  sugli incrementi locali. Gli eventi ricevuti aggiornano la stessa tabella
  letta dalla Home e dal profilo, senza essere riattribuiti al server.
- `history/artwork` offre inventory paginata, richieste a gruppi di quattro
  e JPEG ridotti a 256 px e 512 KiB. I file ricevuti restano in
  `link/history-covers`; non si inviano percorsi locali e si conservano
  copertine già valide.
- `subsonic/scrobble` inoltrato registra un play nella stessa cronologia.
- Verifica mirata: 122 test combinati delle fasi 1–2 passano; Ruff e
  `git diff --check` passano.

### Fatto: fase 3 (impostazioni audio)

- `POST preferences` sincronizza preset EQ, impostazioni di normalizzazione e
  AutoMix e offset dei testi per brano, con validazione, limiti e conflitto LWW
  per `updatedMs` e `origin`.
- Store separato persistente; le impostazioni sono conservate e inoltrate ai
  telefoni collegati. Il player del server non applica impostazioni audio che
  non può rappresentare senza perdita.
- Verifica mirata: 33 test Link preferences, router e connessione passano;
  Ruff e `git diff --check` passano. La suite completa era già stata lanciata
  dall'utente.

## Dove siamo oggi

| Area | Upstream | Mornye-Python |
|---|---|---|
| Abbinamento col PIN, mDNS, certificato fisso, `ws` | sì | sì |
| Accesso remoto TCP passthrough con indirizzo pubblico | non richiede modifiche | sì; funziona con l'app attuale |
| TLS terminato da reverse proxy con header fidati e HTTP upstream | no (client) | sì lato server; app attuale incompatibile |
| Annuncio opzionale di TLS pubblico | proposta in attesa di accordo | sì, sperimentale e off per default |
| `/rest` OpenSubsonic con le chiavi dei dispositivi | sì | sì |
| Comandi del player: `state`, `command`, `handoff/play\|append`, `queue/add`, `player/details`, `resolve`, `PUT files/` | sì | sì |
| Profilo e impostazioni dell'app (`preferences/profile`, `preferences/app`) | sì | sì |
| `handoff/current` | sì | sì |
| Raccolte: `collections` + `collections.changed` (loved, wishlist, playlist, playlistTrack, favoriteArtist) | sì | sì |
| Cronologia: `history`, `history/artwork` | sì | sì |
| Impostazioni audio: `POST preferences` (preset EQ, normalizzazione, AutoMix, offset dei testi per brano) | sì | sì |
| Download: `downloads`, `downloads.subscribe/changed/delta`; `open` | sì (feature `downloads`, `open`) | sì |
| Lavori sui file: `library/jobs`, `library.job` | sì (feature `library.jobs`) | sì (10 azioni, cover e testi inclusi) |
| Trasferimenti: `transfers/offer`, `transfers.status/cancel` | sì | sì (ricezione, invio, stato e metadati Subsonic) |
| Libreria del telefono sul computer: `phone/catalog`, `phone/covers`, `files.request/sending/failed/lyrics/delete` | sì | sì (sorgente Player, richiesta audio, testi, cover e cancellazione confermata) |
| Play together: `together/start\|align\|stop\|time`, `together.state/action` | sì | sì (clock sync e cue temporizzati; `canNudge: false`) |
| Op Subsonic inoltrate: `getPlayQueue`, `savePlayQueue`, `star`, `unstar`, `getStarred(2)`, `scrobble`, playlist | sì | sì (stesse tabelle Player di `/rest`; `collections.changed`) |
| `lyrics.translation(.request)` sul socket | sì | sì (relay/cache limitata; validazione del payload) |
| Abbinamento senza PIN, `connect.devices`, più computer abbinati fra loro | no | **sì** (estensioni nostre) |
| Funzionamento senza interfaccia, Docker, più account, casse del server, cast | no | **sì** |

Nota sulla negoziazione: l'app considera un host che **non** manda `features` come
uno che le ha tutte (`downloads`, `open`, `library.jobs`). Noi mandiamo
sempre la lista, quindi oggi l'app non ci chiede quelle tre cose. Ogni fase
che ne completa una la aggiunge a `FEATURES` in `link_server.py`; mai prima.

## Principi

1. **Il formato upstream è il contratto.** Si porta il formato JSON, non il
   codice Dart. Ogni fase parte leggendo il modulo upstream indicato e ne
   trasforma gli esempi in test di conformità (`tests/link_conformance/`),
   con fixture JSON copiate dai test Dart (`test/link_*_test.dart`).
2. **Il server è un hub: conserva anche quello che non usa.** Le voci
   sincronizzate (preset EQ di una piattaforma diversa, impostazioni AutoMix,
   offset dei testi) vengono tenute e girate agli altri telefoni anche se il
   player di Mornye-Python non le applica. È già così per `preferences/app`.
3. **Un solo store per dato.** Le raccolte via Link, `/rest` (star, playlist)
   e l'estensione `playlists` leggono e scrivono le stesse tabelle, così un
   cambiamento da qualunque parte arriva a tutti.
4. **Un account.** Link resta uno per processo e in multi-utente lavora
   sull'account del primo admin, come oggi (`connect_owner`).
5. Una fase = un commit (o una serie) con test, voce nel CHANGELOG e
   aggiornamento di `docs/architecture/link-protocol.md` e della guida.

## Fase 0: fondamenta (prima di tutto il resto)

- **Router delle op.** Oggi `/mornye/v1/{op}` passa da `link_bridge.py`.
  Serve una tabella `op → handler` con registrazione per modulo (come
  `LinkHostRouter` upstream), errori fuori protocollo trasformati in
  `unavailable`, e `_method` per le op GET/POST.
- **Indice del catalogo.** Gli id `l:<id libreria>` / `d:<id cronologia>` e la
  risoluzione `TrackRef → song id` (`songIdForRef`, `songIdForTrack`) servono
  a raccolte, cronologia, trasferimenti e lavori. Verificare cosa copre già
  `catalog.song_for_ref` e completare l'ordine di risoluzione upstream
  (`link_track_refs.dart`, `link_catalog_index.dart`).
- **Motore di sync generico.** Raccolte e cronologia usano lo stesso schema:
  id di sync casuale per database, contatore di sequenza, una riga di
  cambiamento per chiave, tombstone, `origin`/`updatedMs` dell'autore
  conservati, flag "sto applicando cambiamenti altrui". Upstream lo fa con
  trigger SQLite (`link_collection_sync_schema.dart`): stessa scelta qui, così
  ogni scrittore (pagina, Subsonic, backup) viene tracciato.
- **Banco di prova.** Un client Link finto in Python (abbinamento, `ws`,
  chiamate firmate) per i test end-to-end, riusabile in tutte le fasi.
- **Controllo della deriva.** Uno script che confronta `link_protocol.dart` e
  i file `sync/*_protocol.dart` col commit di riferimento e segnala cosa è
  cambiato upstream.

## Fase 1: raccolte (`collections`)

Upstream: `sync/link_sync_protocol.dart`, `link_sync_handlers.dart`,
`link_collection_sync_store.dart`, `link_collection_sync_schema.dart`.

- `GET collections?since&device&limit` paginato (`cursor`, `latest`, `more`),
  `POST collections` con `{"device","changes"}`, frame `collections.changed`.
- Tipi: `loved` (→ `player_favorites`), `playlist` e `playlistTrack` (→
  le playlist del Player), `wishlist` e `favoriteArtist` (tabelle nuove se
  non esistono: verificare `personal_home.py`).
- `coverUrl`: tenere solo URL web, come upstream.
- Le op Subsonic `star`/`unstar`/`getStarred`/playlist scrivono nello stesso
  store, così un telefono vede i cambiamenti fatti da Symfonium e viceversa.
- L'estensione `playlists` resta per i client nostri, ma sopra lo stesso store.
- Test: due client finti che si sincronizzano solo passando dal server, con
  tombstone, conflitti a parità di `updatedMs` e reset del server
  (`since > latest`).

## Fase 2: cronologia di ascolto (`history`)

Upstream: `sync/link_history_sync_schema.dart`, `link_history_sync_store.dart`,
`link_history_artwork.dart`.

- Tabella `listening` per giorno e brano; `listening_sync` con i totali di
  ogni autore per (origin, giorno, chiave del brano dell'autore) e
  `local_key`; `listening_sync_state`.
- Seed dei totali esistenti (`core/listening.py`, `listener_profile.py`) al
  primo avvio, così il primo sync unisce le statistiche dei due lati.
- `history/artwork` per le copertine dei brani che il server non ha.
- La Home e il profilo d'ascolto del web contano anche gli ascolti dei telefoni.

## Fase 3: impostazioni audio (`POST preferences`)

Upstream: `sync/link_sound_sync_protocol.dart`, `link_sound_sync_store.dart`,
`link_sound_sync_handlers.dart`.

- Voci: `eqPreset` (preset dell'utente, `EqualizerSettings`), `setting`
  (normalizzazione, forma delle transizioni AutoMix), `songLyricOffset`
  (`"title|artist"`, da -2000 a 2000 ms).
- Una sola risposta lascia i due lati uguali; ultimo che scrive vince, con
  tombstone.
- Conversione dei preset nel modello EQ di `native_player` solo se le bande
  coincidono; altrimenti la voce si conserva e si gira, senza applicarla.
- Gli offset per brano possono servire anche ai testi del Player web (nuovo).

## Fase 4: download e link condivisi (`downloads`, `open`)

Upstream: `desktop/link_downloads.dart`, `features/link_downloads.dart`.

- `GET downloads` (ultimi N elementi della coda), `POST downloads`
  (accodare tracce, servizio facoltativo), `downloads.subscribe` →
  snapshot completo poi `downloads.delta`; `downloads.changed` per i client
  vecchi.
- `open`: aprire un link HTTP(S) nel browser del server, come fa il desktop
  upstream. Le richieste `downloads` da URL usano il client metadata delle
  estensioni per ricavare le tracce.
- Collegato a `application/queue_service.py`. I file finiscono nella cartella
  di download dell'account Link.
- Solo alla fine: `downloads` e `open` in `FEATURES`.

### Fatto: fase 4 (download e link condivisi)

- `GET/POST downloads`: snapshot degli ultimi 200 brani, aggiunta di tracce o
  risoluzione di URL Spotify e catalogo supportati dalle estensioni, con
  accodamento nella coda persistente `--web` dell'account Link.
- `downloads.subscribe` manda lo snapshot iniziale; le transizioni della coda
  mandano `downloads.delta` ai telefoni sottoscritti e snapshot
  `downloads.changed` agli altri client. Limite 500 tracce per richiesta.
- `POST open` apre nel browser del server solo URL HTTP(S). Le feature
  `downloads` e `open` sono annunciate quando il web host ha collegato la coda.
- Verifica mirata: 83 test tra coda, Link e isolamento web passano; Ruff e
  `git diff --check` passano. La suite completa era già stata lanciata
  dall'utente.

## Fase 5: trasferimenti e aggiornamento metadati

Upstream: `link_transfers.dart`, `desktop/link_desktop_transfers.dart`,
`desktop/link_arriving_files.dart`, `desktop/link_transfer_songs.dart`,
`features/link_metadata_update.dart`.

- Telefono → server: `transfers/offer` (`{"transferId","songs"}`, risposta
  `{"accepted"}`), poi i file con `PUT files/`, stato con `transfers.status`,
  stop con `transfers.cancel`. **I file finiscono nella libreria del server**
  (richiesta della issue), con tag e copertine, e il catalogo manda
  `catalog.changed`.
- Server → telefono: `transfers.offer` dalla pagina web (anche a blocchi, con
  il limite di brani per offerta upstream).
- Pagina "Trasferimenti" nel web.
- Aggiornamento metadati: i brani salvati da un dispositivo ricevono le
  modifiche ai tag fatte dopo.

### Fatto: fase 5 (trasferimenti e aggiornamento metadati)

- `POST transfers/offer` accetta fino a 1000 brani; `PUT files/<id>.<ext>`
  aggiorna il trasferimento in corso. Il server valida i file, applica i tag
  forniti dal telefono, usa il layout sicuro della cartella dell'account e
  avvia una scansione dopo il salvataggio.
- `transfers.status` mostra avanzamento, brani saltati/errori e annullamento;
  lo stato del trasferimento vive in memoria, mentre i file completati restano
  nella libreria.
- Dal pannello **Play on**, **Send queue** offre al telefono i brani locali in
  blocchi da 1000; il telefono scarica audio e copertine tramite la chiave
  Subsonic abbinata. Impostazioni › Mornye Link mostra gli stati, i conteggi
  di saltati/errori e la cronologia recente.
- Gli aggiornamenti dei tag successivi sono letti dal telefono confrontando
  la libreria Subsonic (`search3`); il server espone i campi confrontati e i
  placeholder previsti dal protocollo.
- Verifica mirata: 95 test Link, router, headless, Subsonic e metadati passano; Ruff e
  `git diff --check` passano. `tests/test_link_metadata.py` copre anche il
  confronto dei metadati usato dal telefono.

## Fase 6: lavori sui file (`library/jobs`)

Upstream: `link_library_jobs.dart`, `desktop/link_library_jobs_host.dart`,
`desktop/link_library_executor.dart`.

- Il telefono chiede modifiche ai file del server (tag e altro: definire
  l'elenco esatto leggendo l'executor) e segue l'avanzamento con `library.job`.
- Collegato a `edit_history.py` / `local_processor.py`, con annullamento dove
  c'è già.
- Solo alla fine: `library.jobs` in `FEATURES`.

### Fatto: fase 6 (lavori sui file)

- `GET library/jobs` restituisce le azioni disponibili e i lavori del solo
  dispositivo; `POST library/jobs` accetta ID catalogo `l:`/`d:`, massimo 100
  brani, job ID idempotente, retry e annullamento. I lavori sono seriali,
  limitati e i percorsi non arrivano mai dal telefono.
- Azioni disponibili: `readMetadata`, `editMetadata`, `delete`, `replayGain`,
  `removeReplayGain`, `saveCover`, `saveLyrics`, `convert`,
  `reEnrichPreview` e `reEnrich`. La conversione usa il transcoder condiviso,
  verifica il percorso e rifiuta conversioni lossy → lossless. L'arricchimento mostra un'anteprima, applica solo i campi
  approvati e rifiuta il file se è cambiato dopo l'anteprima. I tag passano dal
  tag editor e dalla cronologia Undo; i cambiamenti al catalogo avviano una
  scansione e inviano `catalog.changed`. La pagina Link mostra stato e
  progressi.
- Il preview di riarricchimento supporta anche cover e testi. Le cover sono
  scaricate con limite di 5 MiB e salvate come immagine incorporata; i testi
  vengono cercati con i provider configurati. L'applicazione scrive solo i
  campi approvati e verifica che il file non sia cambiato dopo il preview.
- `library.jobs` viene annunciata solo quando il Web host ha configurato la
  coda dei lavori.

## Fase 7: resto del player

- `subsonic/getPlayQueue`, `subsonic/savePlayQueue`: coda salvata per telefono;
  se la coda del player del server è cambiata dopo il salvataggio, restituisce
  quella attiva, risolvendo i brani nel catalogo Link.
- `handoff/current` (verificare cosa c'è già).
- `lyrics.translation` e `lyrics.translation.request`: relay tra telefoni,
  cache degli ultimi 50 risultati per le richieste dopo riconnessione, con
  validazione hash/lingua/righe/allineamenti e limite frame di 128 KiB. La
  traduzione resta sul dispositivo che la richiede e usa la sua configurazione
  AI.
- `handoff/current` era già implementata: restituisce la coda, l'indice, la
  posizione e lo stato del dispositivo attivo o di quello richiesto.
### Fatto: fase 7 (Play together)

- `together/time`, `start`, `align` e `stop` scambiano report con timestamp
  wall-clock, ruoli leader/follower, cue con start futuro e notifiche
  `together.state` / `together.action`.
- I cue controllano il player attivo dell'account attraverso Connect Hub;
  possono riallineare un brano già presente nella finestra della coda, fare
  seek e avviare o mettere in pausa a tempo. Se il brano manca, il server
  risponde `found: false` e il telefono può inviare di nuovo la coda.
- Il server dichiara `canNudge: false`: l'allineamento corregge la deriva con
  seek perché il player host non espone una velocità temporanea a pitch fisso.
- Il disconnect del telefono chiude la sessione senza fermare il player.

## Fase 8: libreria del telefono sul server (facoltativa per l'hub)

Upstream: `desktop/link_phone_catalogs.dart`, `link_phone_sources.dart`,
`link_phone_playback.dart`.

### Fatto: fase 8 (libreria del telefono)

- `phone/catalog` riceve pagine fino a 500 brani e conserva un catalogo
  persistente per telefono; `phone/covers` conserva le copertine. Il Player
  web espone la sorgente `phone://catalog` e deduplica i brani locali.
- Il primo ascolto chiede il file con `files.request`, attende l'upload e
  conserva la copia in cache. Testi via `files.lyrics.request`; la cancellazione
  aspetta `files.deleted` e lascia una tombstone fino al catalogo successivo.
- Se manca una cover ricevuta, `coverUrl` viene scaricato da host pubblici
  HTTP(S), senza redirect, con timeout, limite 5 MiB e cache su disco.
- Il playback resta a download completo: `files.sending` può segnalare
  `streamable`, ma il Player web apre una copia chiusa e stabile e non legge un
  file che cresce durante il trasferimento.

### Fatto: op Subsonic inoltrate via Link

- `star`/`unstar`, `getStarred`/`getStarred2` e le operazioni playlist seguono
  il payload dell'upstream `rust_backend/crates/link/src/subsonic/forward.rs`
  al commit `4907776` (SongInfo per i brani, riferimenti per album/artisti,
  `songIds` in lettura e indici per le rimozioni).
- Stelle e playlist scrivono nelle stesse tabelle Player usate da `/rest`;
  i listener esistenti aggiornano il journal e inviano `collections.changed`.
- Fixture JSON in `tests/link_conformance/fixtures/subsonic_forward.json` e
  test delle route/store in `tests/test_link_connect.py`.

### Fase 9.5: accesso remoto lato server

**Fatto e compatibile con l'app attuale**: `MORNYE_LINK_PUBLIC_URL` compare
nella pagina Link, nel CLI (anche `--json`) e nel log di avvio. Il telefono
può inserire manualmente host e porta; un tunnel TCP in passthrough conserva
il certificato Link che l'app verifica.

**Server pronto, client upstream necessario**: `MORNYE_LINK_TRUSTED_PROXY`
limita gli header inoltrati agli IP/CIDR configurati; `MORNYE_LINK_PLAIN_HTTP`
abilita HTTP solo da quei peer. Il rate limit PIN usa l'IP client risolto e
risponde `429` con `Retry-After`. Con proxy fidato `/mornye/local/*` è
disabilitato sul listener pubblico: il proxy locale renderebbe le richieste
remote indistinguibili dai client loopback, quindi anche il token CLI è
rifiutato su quel listener.

**Sperimentale, disattivato per default**: con
`MORNYE_LINK_PUBLIC_TLS=1` e un `MORNYE_LINK_PUBLIC_URL=https://…` esplicito,
`info` e `welcome` aggiungono `{ "public": { "url": "…", "tls": "public" } }`.
È un campo top-level ignorabile dai client vecchi e non è una voce di
`FEATURES`. La proposta per l'app è in
`docs/upstream/link-public-tls-proposal.md` e non è stata pubblicata.

**Ancora da fare upstream**: concordare il formato e aggiornare
`link_client_pairing.dart` e l'apertura delle connessioni per usare CA e nome
host TLS standard solo dopo un abbinamento valido, continuando a controllare
server ID e impronta Link già abbinati. Fino a quel supporto, TLS terminato da
Cloudflare Tunnel o da un proxy HTTP non funziona nell'app attuale.

I test mirati coprono l'env, spoofing degli header, route locali attraverso
proxy, HTTP in chiaro e rate limit PIN; fixture JSON verificano `info` e
`welcome` con e senza l'estensione. Verifica finale sul branch:
`tests/test_link*.py`, `tests/test_web*.py` e `tests/test_subsonic*.py` (421
passati), Ruff e `git diff --check`.

## Fase 9: quello che chiede la issue

Ogni punto della issue e dove si fa:

| Richiesta della issue | Dove |
|---|---|
| Gira come servizio o in Docker (amd64 + arm64), configurato da file o env | 9.1 e 9.4 (systemd e immagini GHCR multi-arch già presenti; compose aggiornati) |
| Libreria da una o più cartelle del server, nuove scansioni e controllo dei file | sì: radici multiple, osservazione automatica e `catalog.changed` |
| Hub di sync per raccolte, cronologia e impostazioni audio, anche con i telefoni non online insieme | fasi 1, 2, 3 |
| Download e trasferimenti dal telefono che finiscono nella libreria del server | fasi 4 e 5 |
| Abbinamento senza schermo: PIN nel log o pagina web minima, elenco e revoca dei dispositivi | 9.2 (la pagina web con elenco e revoca c'è già) |
| Accesso da fuori casa dietro reverse proxy o tunnel, con TLS standard | 9.5: passthrough TCP pronto; TLS terminato sperimentale lato server, client upstream atteso |

Molto viene già dalle fasi 1–5. In più:

1. **Configurazione da env o file** (fatto, più `MORNYE_LINK_BIND`): `MORNYE_LINK=1`, `MORNYE_LINK_NAME`,
   `MORNYE_LINK_PORT`, `MORNYE_LINK_ACCOUNT`, invece di dover accendere Link
   dalla pagina web. Le stesse chiavi si leggono anche dal file di
   configurazione già usato da `--web` (verificare quale in
   `core/env_settings.py`). Documentate in `.env.example` e nella guida Docker.
2. **Abbinamento senza schermo** (fatto, più `allow`/`deny` e `status`): PIN stampato nel log all'apertura della
   finestra di abbinamento, e comandi CLI (`mornye link pair`, `mornye link
   devices`, `mornye link revoke <id>`) che parlano al processo in esecuzione.
   La pagina web resta la via principale.
3. **Più cartelle della libreria e controllo dei file** (fatto): `roots`
   del `LinkServer` include `MORNYE_DOWNLOAD_DIR` e le cartelle in
   `MORNYE_LIBRARY_SCAN_DIRS`; `watchdog` osserva i file audio e i sidecar
   supportati. Le modifiche vengono raggruppate; le scansioni hanno un minimo
   di 30 secondi e riprovano dopo 10 secondi se ne è già attiva una. A scansione
   completata i telefoni ricevono `catalog.changed`.
4. **Immagine Docker pubblicata per amd64 e arm64** (fatto):
   `docker-publish.yml` usa Buildx e pubblica su GHCR; i compose d'esempio
   espongono Link su 47710/tcp e spiegano mDNS (`network_mode: host` o
   indirizzo manuale).
5. **Dietro reverse proxy / tunnel**: TCP passthrough e indirizzo pubblico
   sono pronti e funzionano con l'app attuale; nginx `stream`, HAProxy TCP e
   tunnel TCP mantengono il certificato Link. Il proxy TLS fidato e l'HTTP
   upstream sono implementati; `MORNYE_LINK_PUBLIC_TLS=1` aggiunge un
   annuncio sperimentale a `info` e `welcome`, senza modificare `FEATURES`.
   L'app attuale rifiuta ancora il certificato TLS pubblico. Restano da
   concordare upstream l'estensione e i cambi client per validare CA e hostname
   mantenendo server ID e fingerprint Link abbinati. La bozza inglese è in
   `docs/upstream/link-public-tls-proposal.md` e non è pubblicata. Cloudflare
   Tunnel HTTP e proxy HTTP non funzionano con l'app attuale.
6. **Documentazione** (fatto): [guida Mornye Link su un server](guide/link-server.md)
   con Docker, porte, abbinamento e backup di identità e credenziali.

## Ordine e dimensioni (stima)

| Fase | Cosa sblocca | Dimensione |
|---|---|---|
| 0 Fondamenta | tutto il resto | M |
| 1 Raccolte | hub di sync (issue) | L |
| 2 Cronologia | hub di sync (issue) | M |
| 3 Impostazioni audio | hub di sync (issue) | M |
| 9.1–9.2 Env e abbinamento senza schermo | uso su NAS reale | S |
| 4 Download e `open` | parità | M |
| 5 Trasferimenti | richiesta della issue | L |
| 9.3–9.4, 9.6 Cartelle, Docker, guida | richiesta della issue | M |
| 6 Lavori sui file | parità | M |
| 7 Resto del player, Play together | parità | L |
| 8 Libreria del telefono | parità (facoltativa) | L |
| 9.5 Reverse proxy | attesa modifica client per TLS terminato | passthrough pronto; trusted proxy implementato; annuncio public TLS sperimentale |

Le fasi 9.1–9.2 sono piccole e indipendenti: si possono fare subito, prima
della fase 1, per avere presto un server provabile.

## Rischi

- **Protocollo beta**: upstream può cambiare formato. Lo script di deriva
  (fase 0) e i test di conformità servono a vederlo presto.
- **Funzioni non nostre**: `pair.request` e `connect.devices` non esistono
  nell'app. Restano estensioni per i client Mornye-Python finché upstream non
  le adotta. Proporle upstream con `docs/architecture/link-protocol.md`.
- **Modelli diversi** (EQ, chiavi dei brani, percorsi): si conservano le voci
  dell'autore e si converte solo quando è senza perdita.
- **Concorrenza**: sync, `/rest` e pagine scrivono sugli stessi DB; servono
  transazioni e il flag "sto applicando" come nei trigger upstream.
