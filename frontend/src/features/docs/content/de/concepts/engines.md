Eine Engine ist die Suchmethode, die neue Versionen Ihres Repositorys vorschlägt. Skynet hat sechs native Engines und **Auto**. Jede Engine arbeitet mit Repositorys. Diese Seite erklärt, was jede tut, wann Sie sie wählen und welche Einstellungen sie hat.

Lesen Sie zuerst [So funktioniert die Optimierung](/docs/concepts/optimization), wenn Sie nicht wissen, welche Engine zu Ihrer Aufgabe passt.

## Schnellvergleich

| Engine       | Einstellungen für den Coding-Agenten         | Einstellung „Max. Iterationen“ |
| ------------ | -------------------------------------------- | ------------------------------ |
| Auto         | Nein                                         | Nein                           |
| GEPA         | Nein                                         | Nein                           |
| Best-of-N    | Nein                                         | Nein                           |
| AutoResearch | Ja                                           | Nein                           |
| ShinkaEvolve | Nein. Es hat eine eigene Editor-Einstellung. | Ja                             |

Der Assistent kennzeichnet GEPA und Auto als Optimierer, die den Feedback-Text Ihres Scorers verwenden.

## Auto

Auto ist die Standardwahl für jeden Durchlauf. Es arbeitet in zwei Phasen:

1. Es erkundet mit GEPA, AutoResearch und ShinkaEvolve.
2. Es setzt GEPA ab der besten Version fort, die die Erkundung gefunden hat.

**Wählen Sie sie, wenn** Sie nicht wissen, welche Engine passt. Hier fangen Sie am besten an.

## GEPA

„Reflektierende Evolution mit einer Pareto-Front von Versionen.“ Das Reflexionsmodell liest Score und Feedback jedes Falls und schreibt eine bessere Version. GEPA behält eine Front von Versionen, von denen jede bei einigen Fällen die beste ist.

**Wählen Sie sie, wenn** Ihr Scorer konkretes Feedback gibt und Sie eine starke einzelne Engine möchten.

## Best-of-N

„Unabhängige Vorschläge des Reflexionsmodells; der beste wird behalten.“ Jeder Vorschlag ist von den anderen unabhängig. Skynet bewertet die besten Vorschläge erneut auf den Validierungsfällen.

**Wählen Sie sie, wenn** Sie eine einfache Basislinie zum Vergleich mit anderen Engines möchten.

## AutoResearch

Ein Coding-Agent führt Forschungsrunden aus. Er bearbeitet, bewertet und behält, was hilft, bis das Budget aufgebraucht ist.

**Wählen Sie sie, wenn** eine gute Änderung mehrere Untersuchungsschritte erfordert.

## ShinkaEvolve

„Entwickelt viele Versionen parallel auf Inseln und lernt, welche Modelle sie am meisten verbessern.“ Es ist eine evolutionäre Suche über eine Population von Kandidaten, mit Mutationen und Kreuzungen, die ein Modell schreibt.

**Wählen Sie sie, wenn** Sie breit erkunden möchten und ein größeres Budget haben.

## Einstellungen

### Budget

| Einstellung             | Standard | Bereich                                                        |
| ----------------------- | -------- | -------------------------------------------------------------- |
| Max. Bewertungsläufe    | 200      | 1 bis 100000                              |
| Max. Iterationen        | Aus      | 1 bis 1000. Nur ShinkaEvolve.    |

Ein Bewertungslauf ist ein Aufruf Ihres Scorers auf einem Fall. Die abschließende Neubewertung der Ausgangsversion und des Gewinners zählt nicht gegen **Max. Bewertungsläufe**.

### Einstellungen für den Coding-Agenten

Diese Einstellungen gelten für AutoResearch.

| Einstellung                     | Standard | Bereich                                            |
| ------------------------------- | -------- | -------------------------------------------------- |
| Coding-Agent                    | Pi       | Pi, Codex, OpenCode, OpenCode V2, Prime Agent, Aider, mini-SWE-agent, SWE-agent, OpenHands, OpenHands SDK, Qwen Code, Antigravity SDK, Fabric, Terminus, Goose, Hermes Agent, eve, Grok Build, DeerFlow, Cline, Kimi Code, Code Puppy, Eigener Befehl   |

### Einstellungen für ShinkaEvolve

| Einstellung                                         | Standard                                                         |
| --------------------------------------------------- | ---------------------------------------------------------------- |
| Wie neue Versionen entstehen                        | Einzelner Modellaufruf. Die andere Option ist „Coding-Agent (Pi)“. |
| Inseln                                              | 2 (1 bis 8)                                                      |
| Migrationsintervall                                 | 10                                                               |
| Elternauswahl                                       | Gewichtet. Weitere Optionen: Potenzgesetz, Beam-Suche.           |
| Diff-Bearbeitungen / Vollständige Neufassungen / Kreuzungen | 60 % / 30 % / 10 %. Die Summe muss 100 % ergeben.        |
| Archivgröße                                         | 40                                                               |
| Parallele Auswertungen                              | 2                                                                |
| Parallele Vorschläge                                | 2                                                                |

## Verwandte Seiten

- [So funktioniert die Optimierung](/docs/concepts/optimization)
- [Metriken und Scorer](/docs/concepts/scorers)
- [Durchläufe](/docs/concepts/runs)
- [Budgets und Abrechnung](/docs/concepts/billing)
