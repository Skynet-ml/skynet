[Alle Plattformen anzeigen](/download)

Die Skynet-Mac-App führt Skynet auf Ihrem eigenen Computer aus. Bei lokalen Durchläufen bezahlt Ihr eigener Anbieterschlüssel die Modellaufrufe, und Skynet berechnet keine Modellgebühr. Ein Coding-Agent, zum Beispiel der Proposer, kann über eine Coding-CLI laufen, die auf Ihrem Mac angemeldet ist. Dann bezahlt Ihr CLI-Tarif diesen Agenten. Sie können die App auch mit Ihrem gehosteten Skynet-Konto verknüpfen.

## Voraussetzungen

- Ein Mac mit Apple silicon und macOS 26 oder neuer. Es gibt keinen Build für Intel.
- Kein Docker. Die App enthält die Apple-Laufzeit `container`. Sie führt Postgres und jede Job-Sandbox in einer eigenen schlanken Linux-VM aus. Sie brauchen kein Administratorpasswort.
- Eine Netzwerkverbindung beim ersten Start. Die App lädt einen Linux-Kernel und das Postgres-Image herunter.
- Eine angemeldete Coding-CLI:
  - Claude Code (`claude`) 2.1.226 oder neuer, oder
  - Codex (`codex`) 0.160.0 oder neuer.

> [!WARNING]
> Codex muss mit einem ChatGPT-Konto angemeldet sein. Eine Anmeldung mit einem API-Schlüssel zählt nicht. Eine Anmeldung, die im macOS-Schlüsselbund gespeichert ist, zählt ebenfalls nicht.

### Codex einrichten

Codex muss seine Anmeldedaten in einer Datei speichern. Führen Sie diese Schritte vor dem ersten Start aus:

1. Öffnen Sie `~/.codex/config.toml` und fügen Sie diese Zeile hinzu:

```toml
cli_auth_credentials_store = "file"
```

2. Melden Sie sich mit Ihrem ChatGPT-Konto an:

```bash
codex login
```

## Die App installieren

Die Builds sind ad hoc signiert und nicht notarisiert. macOS blockiert sie, bis Sie das Quarantäne-Attribut entfernen.

1. Öffnen Sie die `.dmg`-Datei.
2. Ziehen Sie **Skynet** in **Programme**.
3. Führen Sie diesen Befehl im Terminal aus:

```bash
xattr -dr com.apple.quarantine /Applications/Skynet.app
```

4. Öffnen Sie Skynet aus **Programme**.

> [!NOTE]
> Der erste Start dauert einige Minuten. Die App lädt den Linux-Kernel und das Postgres-Image herunter, lädt das Sandbox-Image und installiert Python-Pakete.

## Was beim Start passiert

Die App führt diese Schritte der Reihe nach aus:

1. Sie liest den `PATH` aus Ihrer Login-Shell, damit sie Ihre CLI findet.
2. Sie prüft macOS und startet die enthaltene Apple-Laufzeit `container`. Danach prüft sie Ihre Coding-CLI.
3. Sie startet eine lokale Postgres-Datenbank in einer eigenen Linux-VM.
4. Sie lädt das enthaltene Sandbox-Image `skynet-local-sandbox`. Jeder Job läuft in einer eigenen Linux-VM.
5. Sie aktualisiert das Datenbankschema.
6. Sie startet die lokale API und die Web-App und zeigt die Web-App im Fenster.

### Einrichtungsprüfungen

Die App zeigt eine Liste von Prüfungen: **Container runtime**, **Coding CLI**, **Signed in**, **Usage limit**, **Local services** und **Account**. Schlägt eine Prüfung fehl, zeigt die App einen Bildschirm, der Ihnen sagt, was zu tun ist:

| Bildschirm                       | Was zu tun ist                                                                      |
| -------------------------------- | ----------------------------------------------------------------------------------- |
| **Update macOS**                 | Aktualisieren Sie auf macOS 26 oder neuer.                                          |
| **Start the container runtime**  | Prüfen Sie Ihre Netzwerkverbindung. Der erste Start lädt den Linux-Kernel herunter. |
| **The sandbox image is missing** | Installieren Sie einen vollständigen Build der App.                                 |
| **Install a coding CLI**         | Installieren Sie Claude Code oder Codex.                                            |
| **Update your coding CLI**       | Aktualisieren Sie die CLI auf die oben genannte Mindestversion.                     |
| **Sign in to your CLI**          | Melden Sie sich im Terminal bei der CLI an.                                         |
| **Usage limit reached**          | Warten Sie bis zum Zurücksetzen. Danach können wieder neue Jobs starten.            |

Klicken Sie auf **Check again**, nachdem Sie das Problem behoben haben. Klicken Sie auf **Open logs**, um die Protokolldateien zu sehen. Auf dem Bildschirm **Usage limit reached** können Sie auf **Open Skynet anyway** klicken.

## Ihre Daten aus Docker übernehmen

Frühere Builds der App speicherten die Datenbank in Docker. Beim ersten Start eines neuen Builds kopiert die App diese Daten einmal. Die Daten in Docker ändert sie nicht.

- Wenn Docker läuft und Ihre frühere Datenbank enthält, kopiert die App die Daten in ihre neue Datenbank.
- Wenn Docker gestoppt oder nicht installiert ist, zeigt die App einen Hinweis. Um die Daten zu kopieren, starten Sie Docker Desktop und klicken Sie dann auf **Try again**. Um mit einer leeren Datenbank zu starten, klicken Sie auf **Try again** und lassen Sie Docker gestoppt.
- Wenn das Kopieren fehlschlägt, beheben Sie das Problem und klicken Sie auf **Try again**. Oder klicken Sie auf **Start without old data**. Die alten Daten bleiben in Docker.

Wenn Sie mit einer leeren Datenbank gestartet sind, zeigt ein späterer Start mit laufendem Docker den Bildschirm **Choose your database**:

- **Keep the current database** behält die Datenbank, die Sie jetzt nutzen.
- **Replace with the earlier data** ersetzt sie durch die Daten aus Docker.

Vor dem Ersetzen speichert die App eine Sicherung der aktuellen Datenbank im Ordner `backups/` in `~/Library/Application Support/Skynet`. Wenn das Ersetzen fehlschlägt, stellt die App die Sicherung wieder her. Wenn die App während des Ersetzens stoppt, stellt der nächste Start die Sicherung wieder her.

> [!NOTE]
> Nach dem Kopieren können Sie die alten Daten mit `docker volume rm skynet-local-pgdata` entfernen. Danach können Sie Docker Desktop deinstallieren.

## Lokale Durchläufe

Bei lokalen Durchläufen nutzt das Optimierungsmodell Ihren eigenen Anbieterschlüssel. Das Modellmenü zeigt die Modelle der Schlüssel, die Sie gespeichert haben und die geprüft sind. Der Budgethinweis lautet: „Dein Anbieterschlüssel bezahlt die Modellaufrufe. Ein Coding-Agent in deinem CLI-Tarif nutzt diesen Tarif. Skynet berechnet nichts.“ Ohne geprüften Schlüssel ist das Menü leer, und der Hinweis lautet: „Füge einen Anbieterschlüssel hinzu, um ein Modell zu wählen. Dein Schlüssel bezahlt; Skynet berechnet nichts.“ Um einen Schlüssel hinzuzufügen, wählen Sie die Schlüssel-Schaltfläche neben dem Hinweis (**Schlüssel verwalten**).

Die CLI-Namen in der App sind **Claude Code** und **Codex**.

> [!NOTE]
> Die App entfernt API-Schlüssel aus der Umgebung der Prozesse, die sie startet. So verwendet die CLI Ihr Abonnement und keinen API-Schlüssel.

### Den Proposer auf Ihrer CLI ausführen

Die Einstellung **Proposer auf meiner CLI ausführen** legt fest, wo der Proposer-Agent läuft. Die Optionen sind **Agent-Engine (Standard)** und **Aus (isolierter Proposer)**.

**Proposer-Zugriff** legt fest, worauf die CLI zugreifen darf:

- **Nur Arbeitsbereich** ist der Standard. Diese Option verlässt sich auf die eigene Sandbox der jeweiligen CLI.
- **Vollzugriff** führt die CLI mit Ihren Benutzerrechten aus.

> [!WARNING]
> Mit **Vollzugriff** kann die CLI jede Datei lesen, ändern und löschen, auf die Sie Zugriff haben, und auf das Netzwerk zugreifen. Der acceptEdits-Modus von Claude isoliert das Netzwerk nicht, auch nicht mit **Nur Arbeitsbereich**.

## Mit Ihrem Skynet-Konto verknüpfen

Sie benötigen ein Skynet-Konto, um die App zu verwenden. Wenn Sie sich anmelden, verknüpft die App diesen Mac mit Ihrem Konto.

### Auf diesem Mac anmelden

1. Klicken Sie auf **Get started**.
2. Klicken Sie im Schritt **Sign in to Skynet** auf **Continue with Google** oder **Continue with GitHub**. Ihr Standardbrowser öffnet sich. Melden Sie sich dort an und klicken Sie auf **Weiter zur Mac-App**. Der Browser bringt Sie dann zur App zurück.
3. Oder geben Sie Ihre E-Mail-Adresse ein und klicken Sie auf **Continue with email**. Geben Sie den Code ein, den Skynet Ihnen sendet, und klicken Sie auf **Verify code**. Wenn Ihr Konto eine Authenticator-App verwendet, geben Sie auch deren Code ein.

Schlägt die Anmeldung fehl, zeigt die App den Fehler. Versuchen Sie es erneut.

Nach der Verknüpfung kann der Mac:

- Ihren Namen und Ihre E-Mail-Adresse sehen.
- Ihr Guthaben sehen.
- Ihre Durchläufe mit Ihrem Konto synchronisieren.
- Gehostete Modelle nutzen, bezahlt aus Ihrem Guthaben.
- Ihre verbundenen Datenquellen nutzen.
- Über Skynet im Web suchen und surfen.

Die Verknüpfung verwendet einen sicheren Anmeldeablauf (OAuth mit PKCE). Die App speichert ihre Tokens verschlüsselt auf Ihrem Mac. Wenn Sie die Verknüpfung aufheben, widerruft Skynet die Tokens.

### Limits der Verknüpfung

| Limit                              | Wert                                        |
| ---------------------------------- | ------------------------------------------- |
| Verknüpfte Macs pro Konto          | 10                                          |
| Gültigkeitsdauer des Zugriffstokens | 1 Stunde, danach erneuert die App es       |
| Inaktivitätszeitlimit der Verknüpfung | 30 Tage ohne Nutzung                     |
| Maximales Alter der Verknüpfung    | 365 Tage                                    |

Nach dem Inaktivitätszeitlimit oder dem maximalen Alter verknüpfen Sie den Mac erneut.

### Status der Verknüpfung

Die App zeigt einen dieser Status: **Lokaler Modus**, **Auf diesem Computer angemeldet**, **Zum Synchronisieren anmelden** oder **Angemeldet (offline)**.

## Lokale Dienste und Daten

Alle lokalen Dienste lauschen nur auf `127.0.0.1`:

| Dienst   | Portbereich    |
| -------- | -------------- |
| API      | 48100 bis 48119 |
| Web-App  | 48120 bis 48139 |

Die App speichert ihre Daten in `~/Library/Application Support/Skynet`. Der Ordner `logs/` enthält `desktop.log`, `api.log`, `frontend.log`, `migrate.log` und `sandbox-build.log`.

Wenn Sie die App beenden, stoppt sie die Web-App, die API, Postgres und alle VMs der Job-Sandboxes.

### Die App zurücksetzen

> [!WARNING]
> Diese Befehle löschen alle lokalen Daten, einschließlich Ihrer lokalen Durchläufe und Datensätze.

Beenden Sie zuerst die App. Führen Sie dann aus:

```bash
/Applications/Skynet.app/Contents/Resources/container/bin/container volume delete skynet-local-pgdata
rm -rf ~/Library/Application\ Support/Skynet
find ~ -maxdepth 1 -name '.skynet-pg-*' -exec rm -rf {} +
```

## Nächste Schritte

- [Starten Sie einen Durchlauf](/docs/guides/submit).
- Lesen Sie mehr über die [Abrechnung](/docs/concepts/billing) gehosteter Modelle.
- Lesen Sie [Sicherheit](/docs/security).
