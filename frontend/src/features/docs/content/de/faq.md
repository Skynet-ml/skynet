Diese Seite beantwortet häufige Fragen zu Skynet. Jede Antwort verweist auf die Seite mit allen Details.

## Allgemein

### Was ist Skynet?

Skynet ist eine Plattform, die Repositorys anhand Ihrer eigenen Daten und Ihres Scorers optimiert. Sie laden einen Datensatz hoch, beschreiben die Aufgabe und starten einen Durchlauf. Der Durchlauf probiert neue Versionen aus und bewertet sie auf zurückgehaltenen Daten. Lesen Sie zum Einstieg den [Schnellstart](/docs/quickstart).

### Was kann Skynet optimieren?

Skynet ist Optimize Anything: Jeder Durchlauf optimiert ein Repository. Verwenden Sie ein GitHub-, GitLab- oder Bitbucket-Repository, das Sie bereits haben, oder lassen Sie Skynet aus Ihrer Aufgabe und Ihren Daten ein neues erstellen. Der Code kann jede Bibliothek verwenden.

Jede Engine arbeitet mit Repositorys: GEPA, Best-of-N, AutoResearch und ShinkaEvolve.

**Auto** ist die Standardeinstellung. Es erkundet mit mehreren Engines und setzt dann GEPA ab der besten Version fort. Lesen Sie [So funktioniert die Optimierung](/docs/concepts/optimization) und [Engines](/docs/concepts/engines).

### Welche Sprachen unterstützt die Oberfläche?

Die Oberfläche gibt es in 24 Sprachen. Hebräisch ist die Basissprache, und das Layout unterstützt Text von rechts nach links. Die hebräische Dokumentation finden Sie unter [/docs/he](/docs/he).

### Ist Skynet Open Source?

Ja. Der Code steht unter der Lizenz AGPL-3.0. Wenn Sie eine geänderte Version von Skynet als Dienst anbieten, verlangt die Lizenz, dass Sie Ihre Änderungen veröffentlichen.

## Daten

### Welche Dateitypen kann ich hochladen?

Sie können CSV-, JSON-, `.xlsx`- und `.xls`-Dateien hochladen. Bei Excel-Dateien liest Skynet nur das erste Tabellenblatt. Siehe [Einen Datensatz vorbereiten](/docs/guides/datasets).

### Meine Daten haben keine Labels. Was kann ich tun?

Bitten Sie den Agenten, den Datensatz zu labeln. Der Agent erstellt dafür eine Label-Ansicht. Dort labeln Sie Zeilen selbst oder lassen ein KI-Modell Labels vorschlagen, die Sie prüfen. Siehe [Agentenbereich](/docs/guides/agent-panel).

### Wer kann meine Durchläufe und Datensätze sehen?

> [!WARNING]
> Neue Durchläufe sind standardmäßig **Öffentlich**. Ein öffentlicher Durchlauf erscheint in der öffentlichen Suche, und jeder kann seine Ergebnisse durchsuchen.

Setzen Sie beim Einreichen eines Durchlaufs **Sichtbarkeit** auf **Privat**, damit er nicht in der öffentlichen Suche erscheint. Neue Datensätze sind **Eingeschränkt**: Nur Sie und die Personen, die Sie einladen, können sie öffnen. Siehe [Teilen und veröffentlichen](/docs/guides/sharing) und [Sicherheit](/docs/security).

### Trainieren Modellanbieter mit meinen Prompts?

Standardmäßig nicht. Die Standardoption für **Datenschutz bei Modellen** ist **Kein Training**. Sie sendet Prompts nur an Anbieter, die nicht damit trainieren und sie nicht speichern. Diese Einstellung gilt für Aufrufe, die Skynet über Ihr Guthaben abrechnet. BYOK-Aufrufe über OpenRouter folgen den Datenschutzeinstellungen Ihres OpenRouter-Kontos. BYOK-Aufrufe direkt bei einem Anbieter folgen dessen Datenrichtlinie. Siehe [Sicherheit](/docs/security).

## Abrechnung

### Wie rechnet Skynet Durchläufe ab?

Skynet verwendet ein Prepaid-Guthaben. Die Nutzung verwalteter Modelle und deren Aufschlag sowie die Sandbox-Nutzung werden gemessen. Beim Aufladen fällt eine Gebühr an. Bevor kostenpflichtige Arbeit beginnt, reserviert Skynet Spielraum in Ihrem Wallet und im Budget des Durchlaufs. Siehe [Budgets und Abrechnung](/docs/concepts/billing).

### Kann ich meinen eigenen Schlüssel eines Modellanbieters verwenden?

Ja. Bei Nutzung eines eigenen Schlüssels (BYOK) gilt: Ihr Anbieter rechnet Modell-Tokens über Ihren Schlüssel ab. Skynet erhebt keine Modellgebühr. Das Laufbudget deckt nur die Nutzung der Sandbox ab. Skynet verschlüsselt Ihren Schlüssel und zeigt ihn nie wieder an. Siehe [Budgets und Abrechnung](/docs/concepts/billing) und [Sicherheit](/docs/security).

### Kann ich Skynet nutzen, ohne für Modellaufrufe zu bezahlen?

Nicht ganz. Bei lokalen Durchläufen in der [Mac-App](/docs/guides/mac-app) berechnet Skynet keine Modellgebühr, aber Ihr eigener Anbieterschlüssel bezahlt Ihren Anbieter für die Modellaufrufe. Ein Coding-Agent, zum Beispiel der Proposer, kann über Claude Code oder Codex laufen, angemeldet auf Ihrem Mac. Dann bezahlt Ihr CLI-Tarif diesen Agenten. Wenn Sie den Mac mit Ihrem gehosteten Konto verknüpfen, werden gehostete Modelle aus Ihrem Guthaben bezahlt.

## Werkzeuge und Integrationen

### Kann ich Skynet aus meinem eigenen KI-Client steuern?

Ja. Skynet hat einen MCP-Server unter `https://mcp.skynetml.com/mcp`. Sie melden sich mit OAuth an. Der Server hat diese Werkzeuge: `check_run`, `start_run`, `get_run`, `list_runs` und `stop_run`. Siehe [MCP-Server](/docs/mcp).

### Gibt es eine API?

Ja. Generieren Sie unter Einstellungen ein API-Token und senden Sie es dann als `Authorization: Bearer <token>`. Jeder Nutzer hat jeweils ein gültiges Token. Siehe [API](/docs/api).

### Kann der Agentenbereich meine Durchläufe löschen?

Nur, wenn Sie es erlauben. Im Standardmodus **Fragen** fragt der Agent vor jeder Aktion nach. Im Modus **Automatisch** fragt er weiterhin vor destruktiven Aktionen, etwa Löschen oder Einreichen. Siehe [Agentenbereich](/docs/guides/agent-panel).
