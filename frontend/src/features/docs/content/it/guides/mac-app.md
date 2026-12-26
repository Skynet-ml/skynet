[Vedi tutte le piattaforme](/download)

L'app Skynet per Mac esegue Skynet sul tuo computer. Nelle esecuzioni locali, la tua chiave del provider paga le chiamate ai modelli e Skynet non addebita alcuna tariffa per i modelli. Un agente di coding, come il proponente, può girare su una CLI di programmazione con cui hai effettuato l'accesso sul tuo Mac, e lo paga il piano della tua CLI. Puoi anche collegare l'app al tuo account Skynet ospitato.

## Requisiti

- Un Mac con Apple silicon e macOS 26 o successivo. Non esiste una build per Intel.
- Niente Docker. L'app include il runtime `container` di Apple. Esegue Postgres e la sandbox di ogni job, ciascuno nella propria VM Linux leggera. Non serve la password di amministratore.
- Una connessione di rete al primo avvio. L'app scarica un kernel Linux e l'immagine di Postgres.
- Una CLI di programmazione, con accesso effettuato:
  - Claude Code (`claude`) 2.1.226 o successiva, oppure
  - Codex (`codex`) 0.160.0 o successiva.

> [!WARNING]
> Codex deve usare l'accesso con ChatGPT. Un accesso con una chiave API non è valido. Non è valido nemmeno un login conservato nel Portachiavi di macOS.

### Configurare Codex

Codex deve conservare le sue credenziali in un file. Completa questi passaggi prima del primo avvio:

1. Apri `~/.codex/config.toml` e aggiungi questa riga:

```toml
cli_auth_credentials_store = "file"
```

2. Accedi con il tuo account ChatGPT:

```bash
codex login
```

## Installare l'app

Le build hanno una firma ad hoc e non sono notarizzate. macOS le blocca finché non rimuovi il flag di quarantena.

1. Apri il file `.dmg`.
2. Trascina **Skynet** in **Applicazioni**.
3. Esegui questo comando nel Terminale:

```bash
xattr -dr com.apple.quarantine /Applications/Skynet.app
```

4. Apri Skynet da **Applicazioni**.

> [!NOTE]
> Il primo avvio richiede alcuni minuti. L'app scarica il kernel Linux e l'immagine di Postgres, carica l'immagine della sandbox e installa i pacchetti Python.

## Che cosa succede all'avvio

L'app esegue questi passaggi in ordine:

1. Legge il `PATH` dalla tua shell di login, per trovare la tua CLI.
2. Controlla macOS e avvia il runtime `container` di Apple incluso. Poi controlla la tua CLI di programmazione.
3. Avvia un database Postgres locale nella sua VM Linux.
4. Carica l'immagine della sandbox inclusa `skynet-local-sandbox`. Ogni job viene eseguito nella propria VM Linux.
5. Aggiorna lo schema del database.
6. Avvia l'API locale e l'app web, e mostra l'app web nella finestra.

### Controlli iniziali

L'app mostra un elenco di controlli: **Container runtime**, **Coding CLI**, **Signed in**, **Usage limit**, **Local services** e **Account**. Se un controllo non riesce, l'app mostra una schermata che ti dice cosa fare:

| Schermata                        | Che cosa fare                                                                     |
| -------------------------------- | --------------------------------------------------------------------------------- |
| **Update macOS**                 | Aggiorna a macOS 26 o successivo.                                                 |
| **Start the container runtime**  | Controlla la connessione di rete. Il primo avvio scarica il kernel Linux.         |
| **The sandbox image is missing** | Installa una build completa dell'app.                                             |
| **Install a coding CLI**         | Installa Claude Code o Codex.                                                     |
| **Update your coding CLI**       | Aggiorna la CLI alla versione minima indicata sopra.                              |
| **Sign in to your CLI**          | Accedi alla CLI nel Terminale.                                                    |
| **Usage limit reached**          | Attendi l'orario di ripristino. I nuovi job possono ripartire dopo il ripristino. |

Fai clic su **Check again** dopo aver risolto il problema. Fai clic su **Open logs** per vedere i file di log. Nella schermata **Usage limit reached**, puoi fare clic su **Open Skynet anyway**.

## Spostare i tuoi dati da Docker

Le build precedenti dell'app tenevano il database in Docker. Al primo avvio di una nuova build, l'app copia questi dati una sola volta. Non modifica i dati in Docker.

- Se Docker è in esecuzione e contiene il tuo database precedente, l'app copia i dati nel suo nuovo database.
- Se Docker è fermo o non è installato, l'app mostra un avviso. Per copiare i dati, avvia Docker Desktop e poi fai clic su **Try again**. Per iniziare con un database vuoto, fai clic su **Try again** e lascia Docker fermo.
- Se la copia non riesce, risolvi il problema e fai clic su **Try again**. Oppure fai clic su **Start without old data**. I vecchi dati restano in Docker.

Se hai iniziato con un database vuoto, un avvio successivo con Docker in esecuzione mostra la schermata **Choose your database**:

- **Keep the current database** mantiene il database che usi ora.
- **Replace with the earlier data** lo sostituisce con i dati di Docker.

Prima di una sostituzione, l'app salva un backup del database attuale nella cartella `backups/` in `~/Library/Application Support/Skynet`. Se la sostituzione non riesce, l'app ripristina il backup. Se l'app si ferma durante una sostituzione, l'avvio successivo ripristina il backup.

> [!NOTE]
> Dopo la copia, puoi rimuovere i vecchi dati con `docker volume rm skynet-local-pgdata`. Poi puoi disinstallare Docker Desktop.

## Esecuzioni locali

Nelle esecuzioni locali, il modello di ottimizzazione usa la tua chiave del provider. Il menu dei modelli mostra i modelli delle chiavi che hai salvato e che sono verificate. La nota sul budget dice: «La tua chiave del provider paga le chiamate al modello. Un agente di coding sul tuo piano CLI usa quel piano. Skynet non addebita nulla.» Senza chiavi verificate, il menu è vuoto e il suggerimento dice: «Aggiungi una chiave del provider per scegliere un modello. Paga la tua chiave; Skynet non addebita nulla.» Per aggiungere una chiave, seleziona il pulsante con la chiave accanto al suggerimento (**Gestisci le chiavi**).

Nell'app i nomi delle CLI sono **Claude Code** e **Codex**.

> [!NOTE]
> L'app rimuove le chiavi API dall'ambiente dei processi che avvia. Così la CLI usa il tuo abbonamento, non una chiave API.

### Eseguire il proponente sulla tua CLI

L'impostazione **Esegui il proponente sulla mia CLI** controlla dove viene eseguito l'agente proponente. Le scelte sono **Motore dell'agente (predefinito)** e **Disattivato (proponente isolato)**.

**Accesso del proponente** stabilisce che cosa può toccare la CLI:

- **Solo area di lavoro** è il valore predefinito. Si affida alla sandbox propria di ogni CLI.
- **Accesso completo** esegue la CLI con i tuoi privilegi utente.

> [!WARNING]
> Con **Accesso completo**, la CLI può leggere, modificare ed eliminare qualsiasi file a cui hai accesso tu, e raggiungere la rete. La modalità acceptEdits di Claude non isola la rete, nemmeno con **Solo area di lavoro**.

## Collegare l'app al tuo account Skynet

Per usare l'app ti serve un account Skynet. Quando accedi, l'app collega questo Mac al tuo account.

### Accedere su questo Mac

1. Fai clic su **Get started**.
2. Al passaggio **Sign in to Skynet**, fai clic su **Continue with Google** o **Continue with GitHub**. Si apre il tuo browser predefinito. Accedi lì e fai clic su **Continua nell’app per Mac**. Il browser ti riporta all'app.
3. Oppure digita il tuo indirizzo email e fai clic su **Continue with email**. Digita il codice che Skynet ti invia e fai clic su **Verify code**. Se il tuo account usa un'app di autenticazione, digita anche il suo codice.

Se l'accesso non riesce, l'app mostra l'errore. Riprova.

Una volta collegato, il Mac può:

- Vedere il tuo nome e la tua email.
- Vedere il tuo saldo.
- Sincronizzare le tue esecuzioni con il tuo account.
- Usare i modelli ospitati, pagati dal tuo saldo.
- Usare le tue origini dati collegate.
- Cercare e navigare sul web tramite Skynet.

Il collegamento usa un flusso di accesso sicuro (OAuth con PKCE). L'app conserva i suoi token cifrati sul tuo Mac. Quando scolleghi il Mac, Skynet revoca i token.

### Limiti del collegamento

| Limite                                | Valore                                     |
| ------------------------------------- | ------------------------------------------ |
| Mac collegati per ogni account        | 10                                         |
| Durata del token di accesso           | 1 ora, poi l'app lo rinnova                |
| Timeout di inattività del collegamento | 30 giorni senza utilizzo                  |
| Durata massima del collegamento       | 365 giorni                                 |

Dopo il timeout di inattività o la durata massima, collega di nuovo il Mac.

### Stato del collegamento

L'app mostra uno di questi stati: **Modalità locale**, **Accesso effettuato su questo computer**, **Accedi per sincronizzare** o **Accesso effettuato (offline)**.

## Servizi e dati locali

Tutti i servizi locali sono in ascolto solo su `127.0.0.1`:

| Servizio   | Intervallo di porte |
| ---------- | ------------------- |
| API        | Da 48100 a 48119    |
| App web    | Da 48120 a 48139    |

L'app conserva i suoi dati in `~/Library/Application Support/Skynet`. La cartella `logs/` contiene `desktop.log`, `api.log`, `frontend.log`, `migrate.log` e `sandbox-build.log`.

Quando chiudi l'app, si fermano l'app web, l'API, Postgres e tutte le VM delle sandbox dei job.

### Reimpostare l'app

> [!WARNING]
> Questi comandi eliminano tutti i dati locali, incluse le tue esecuzioni e i tuoi dataset locali.

Chiudi prima l'app. Poi esegui:

```bash
/Applications/Skynet.app/Contents/Resources/container/bin/container volume delete skynet-local-pgdata
rm -rf ~/Library/Application\ Support/Skynet
find ~ -maxdepth 1 -name '.skynet-pg-*' -exec rm -rf {} +
```

## Passaggi successivi

- [Avvia un'esecuzione](/docs/guides/submit).
- Leggi la pagina sulla [fatturazione](/docs/concepts/billing) per i modelli ospitati.
- Leggi [Sicurezza](/docs/security).
