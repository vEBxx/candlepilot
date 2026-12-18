# CandlePilot Verbesserungs-Ablauf

Dieses Projekt wird von fuenf KI-Rollen verbessert. Jede Rolle legt ihre Ergebnisse als Datei hier ab.

## Rollen und Dateien

1. Research (ci-research): `improvements/research/findings-<JJJJ-MM-TT>-<lauf>.md`
2. Bewertung und Planung (ci-evaluate): `improvements/plans/plan-<NNN>.md` (Status FREIGEGEBEN oder ABGELEHNT)
3. Umsetzung (ci-implement): eigener Branch `improve/plan-<NNN>`, Bericht `improvements/rounds/plan-<NNN>/implementation.md`
4. Unabhaengiger Test (ci-test-qa): `improvements/rounds/plan-<NNN>/test-report.md` (BESTANDEN oder NICHT BESTANDEN)
5. Bericht (ci-report): `improvements/reports/round-<NNN>.md`

## Harte Regeln

- Die Originalversion (Branch `main`) wird nie direkt geaendert. Jede Runde laeuft auf einem eigenen Branch oder in einer Kopie.
- Kein Merge, kein Push und keine Veroeffentlichung ohne Freigabe.
- Ein Update wird nur verteilt, wenn der Test-Agent BESTANDEN meldet und der Projektleiter (Buffy) ausdruecklich bestaetigt.
- Die App prueft Updates ueber GitHub Releases dieses Repos (github.com/vEBxx/candlepilot): neueste Veroeffentlichung lesen, Version mit der eigenen vergleichen, Datei laden, Pruefsumme pruefen, nachfragen, installieren, bei Fehler zurueckrollen.

## Update-Ablauf

1. Improve-Branch ist getestet (BESTANDEN) und der Bericht liegt vor.
2. Buffy prueft Bericht und Testbericht und bestaetigt die Freigabe.
3. Erst dann wird der Branch in `main` uebernommen und eine GitHub-Release mit Versionsnummer, Datei und Pruefsumme erstellt.
4. Die App findet das Update beim naechsten Start oder auf Klick und fragt vor der Installation nach.
