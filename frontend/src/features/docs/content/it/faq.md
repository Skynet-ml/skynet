Questa pagina risponde alle domande più comuni su Skynet. Ogni risposta rimanda alla pagina con tutti i dettagli.

## Generale

### Che cos'è Skynet?

Skynet è una piattaforma che ottimizza repository con i tuoi dati e il tuo scorer. Carichi un dataset, descrivi l'attività e avvii un'esecuzione. L'esecuzione prova nuove versioni e assegna loro un punteggio su dati tenuti da parte. Per iniziare, leggi l'[Avvio rapido](/docs/quickstart).

### Che cosa può ottimizzare Skynet?

Skynet è Optimize Anything: ogni esecuzione ottimizza un repository. Usa un repository GitHub, GitLab o Bitbucket che hai già, oppure lascia che Skynet ne crei uno nuovo dalla tua attività e dai tuoi dati. Il codice può usare qualsiasi libreria.

Ogni motore lavora sui repository: GEPA, Best-of-N, AutoResearch e ShinkaEvolve.

**Auto** è il valore predefinito. Esplora con diversi motori, poi continua GEPA dalla versione migliore. Leggi [Come funziona l'ottimizzazione](/docs/concepts/optimization) e [Motori](/docs/concepts/engines).

### Quali lingue supporta l'interfaccia?

L'interfaccia è disponibile in 24 lingue. L'ebraico è la lingua di base e il layout supporta il testo da destra a sinistra. La documentazione in ebraico è su [/docs/he](/docs/he).

### Skynet è open source?

Sì. Il codice usa la licenza AGPL-3.0. Se offri come servizio una versione modificata di Skynet, la licenza ti obbliga a condividere le tue modifiche.

## Dati

### Quali tipi di file posso caricare?

Puoi caricare file CSV, JSON, `.xlsx` e `.xls`. Per i file Excel, Skynet legge solo il primo foglio. Vedi [Preparare un dataset](/docs/guides/datasets).

### I miei dati non hanno etichette. Che cosa posso fare?

Chiedi all'agente di etichettare il dataset. L'agente crea una vista di etichettatura per il dataset. Lì etichetti le righe da solo, oppure lasci che un modello IA suggerisca etichette mentre tu le revisioni. Vedi il [pannello dell'agente](/docs/guides/agent-panel).

### Chi può vedere le mie esecuzioni e i miei dataset?

> [!WARNING]
> Le nuove esecuzioni sono **Pubbliche** per impostazione predefinita. Un'esecuzione pubblica compare nella ricerca pubblica e chiunque può sfogliarne i risultati.

Imposta **Visibilità** su **Privata** quando invii un'esecuzione per tenerla fuori dalla ricerca pubblica. I nuovi dataset sono **Limitati**: solo tu e le persone che inviti potete aprirli. Vedi [Condivisione](/docs/guides/sharing) e [Sicurezza](/docs/security).

### I provider di modelli si addestrano sui miei prompt?

Per impostazione predefinita, no. L'opzione predefinita di **Privacy dei dati dei modelli** è **Nessun addestramento**. Invia i prompt solo ai provider che non li usano per l'addestramento e non li conservano. Questa impostazione si applica alle chiamate che Skynet addebita al tuo saldo. Le chiamate BYOK tramite OpenRouter seguono le impostazioni di privacy del tuo account OpenRouter. Le chiamate BYOK dirette seguono la politica sui dati del provider. Vedi [Sicurezza](/docs/security).

## Fatturazione

### Come addebita Skynet le esecuzioni?

Skynet usa un saldo prepagato. L'uso dei modelli gestiti e il relativo ricarico, insieme all'uso della sandbox, sono misurati. La ricarica del saldo prevede una commissione. Prima che inizi un lavoro a pagamento, Skynet riserva un margine nel tuo portafoglio e nel budget dell'esecuzione. Vedi [Fatturazione](/docs/concepts/billing).

### Posso usare la chiave del mio provider di modelli?

Sì. Con la tua chiave (BYOK), il provider addebita i token del modello sulla tua chiave. Skynet non applica costi per il modello. Il budget dell’esecuzione copre solo l’uso della sandbox. Skynet cifra la tua chiave e non la mostra mai più. Vedi [Fatturazione](/docs/concepts/billing) e [Sicurezza](/docs/security).

### Posso usare Skynet senza pagare le chiamate ai modelli?

Non del tutto. Nelle esecuzioni locali dell'[app per Mac](/docs/guides/mac-app), Skynet non addebita alcuna tariffa per i modelli, ma la tua chiave del provider paga il tuo provider per le chiamate ai modelli. Un agente di coding, come il proponente, può girare su Claude Code o Codex, con l'accesso effettuato sul tuo Mac. In quel caso è il piano della tua CLI a pagare quell'agente. Se colleghi il Mac al tuo account ospitato, i modelli ospitati si pagano con il tuo saldo.

## Strumenti e integrazioni

### Posso controllare Skynet dal mio client IA?

Sì. Skynet ha un server MCP all'indirizzo `https://mcp.skynetml.com/mcp`. Accedi con OAuth. Il server offre questi strumenti: `check_run`, `start_run`, `get_run`, `list_runs` e `stop_run`. Vedi [MCP](/docs/mcp).

### Esiste un'API?

Sì. Genera un token API nelle Impostazioni, poi invialo come `Authorization: Bearer <token>`. Ogni utente ha un solo token valido alla volta. Vedi [API](/docs/api).

### Il pannello dell'agente può eliminare le mie esecuzioni?

Solo se lo consenti. Nella modalità predefinita **Chiedi**, l'agente chiede conferma prima di ogni azione. Nella modalità **Automatico**, chiede comunque conferma prima delle azioni distruttive, come l'eliminazione o l'invio. Vedi [Pannello dell'agente](/docs/guides/agent-panel).
