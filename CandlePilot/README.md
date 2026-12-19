# CandlePilot – Paper-Trading und Live-Modus mit Sicherheits-Gate

CandlePilot ist eine Windows-Desktop-App für Krypto-Candlestick-Trading mit
automatischem **Paper-Trading** (virtuellem Geld). Die Oberfläche ist ein
dunkles Trading-Terminal nach der Design-Vorlage von vie v. In Phase 2a kam die
**lokale KI über LM Studio** als wählbare Strategie dazu, in Phase 2b der
ehrliche **Backtest**, in Phase 3a der **Schalter zwischen Testmodus und Live-Modus**
mit strengem Sicherheits-Gate (siehe unten). **Live ist ab Werk AUS**; ohne
erfüllte Bedingungen, bestandenen Backtest und ausdrückliche Bestätigung bleibt
es beim Spielgeld.

![Screenshot der App](preview/screenshot.png)

![Backtest-Ansicht](preview/backtest.png)

![Live-Modus mit Warn-Banner](preview/live_mode.png)

## Was die App kann

- **Live-Kerzen** für Krypto von öffentlichen Börsen-APIs ohne Anmeldung:
  Binance, OKX und Bybit. Ist eine Quelle nicht erreichbar, nimmt die App
  automatisch die nächste (die aktive Quelle steht oben in der Statusanzeige).
- **Zeitrahmen** 1 Minute und 5 Minuten, Symbole BTC, ETH, SOL, BNB und XRP gegen USDT.
- **Kopfzeile**: Logo, Status (online / live mit Quelle und Uhrzeit),
  Guthaben, unübersehbare Modus-Anzeige („TESTMODUS · SPIELGELD“ in Cyan bzw.
  „LIVE · ECHTGELD“ in Rot mit Warn-Banner), Uhrzeit und der große rote
  **NOT-AUS**-Knopf (immer sichtbar, wirkt auch im Live-Modus).
- **Preiszeile**: Coin-Badge, Symbol-Auswahl, großer Kurs, Prozentänderung
  grün/rot, Kursverlauf (Sparkline) und Hoch / Tief / Volumen.
- **Chart**: Candlesticks mit Gitter, drei EMA-Linien in verschiedenen Farben
  (EMA 9, EMA 21, EMA 50) mit Preis-Etiketten rechts, darunter Volumen-Balken,
  MACD und RSI. Dazu Markierungen für Signale, Trade-Einstieg/-Ausstieg sowie
  Stop-Loss-, Take-Profit- und Einstiegslinien bei offener Position.
- **Linke Icon-Leiste** mit sieben Ansichten:
  - **Dashboard** – Kontostand, Gewinn/Verlust, Trades heute, Trefferquote,
    KI-Einschätzung, Marktstimmung, letzte Trades und letzte Signale.
  - **Live Chart** – Chart, schwebende Karte der offenen Papier-Position
    (Einsatz, Einstieg, Gewinn/Verlust, Take Profit, Stop Loss, Button
    „Position schliessen“), KI-Bereich, Risiko-Status, Marktstimmung.
  - **Positionen** – offene Papier-Position mit allen Werten, Risiko-Status und
    aktive Risiko-Regeln.
  - **KI** – was die Strategie gerade entscheidet und warum, welcher Schritt
    als nächstes kommt, Indikator-Werte und wie die Strategie arbeitet.
  - **Backtest** – ehrlicher Test der Strategie auf historischen Kursdaten mit
    Training/Test-Trennung, Walk-Forward, Warnhinweisen, Bericht und Kapitalkurve
    (siehe eigener Abschnitt unten).
  - **Historie** – Handelsprotokoll, Statistik gesamt, Ergebnis pro Tag und
    Audit-Protokoll (KI-Entscheidungen, Risiko-Ablehnungen, Orders, Moduswechsel).
  - **Einstellungen** – Risiko-Regeln ändern, Strategie/KI, Konto & Kosten, Not-Aus-Erklärung,
    Live-Modus mit Gate, Börsenschlüssel, **Updates** (Version, Update-Quelle, Suche, Installation),
    Papierkonto zurücksetzen.
- **Paper-Trading-Konto** mit 100 € Startguthaben. Jeder Kauf und Verkauf
  rechnet **Gebühr (0,10 % je Seite) und Spread (0,05 %, je Seite die Hälfte)**
  ein. Gekauft wird zum Ask-Kurs, verkauft zum Bid-Kurs.
- **Strategie** (in den Einstellungen wählbar): **Trend/DCA (EMA-200-Filter)** (Standard), **4h-Donchian-Breakout**, **Regelstrategie** (EMA-Kreuzung mit RSI-Filter)
  oder **Lokale KI (LM Studio)**. Details zur KI stehen im eigenen Abschnitt unten.
  Die Regelstrategie arbeitet so:
  - Kauf: EMA 9 kreuzt über EMA 21 und RSI(14) liegt unter 70.
  - Verkauf: EMA 9 kreuzt unter EMA 21 oder RSI(14) steigt über 80.
  - Trades sind nur Long, es ist immer höchstens eine Position offen.
- **Risiko-Regeln** (in der App unter „Einstellungen“ änderbar):
  - Einsatz pro Trade: 1,00 €
  - Stop-Loss 0,60 %, Take-Profit 1,00 % (gerechnet ab Einstiegskurs)
  - Tagesverlust-Grenze 3,00 €: danach Pause bis zum nächsten Tag
  - höchstens 5 Trades pro Stunde und 20 Trades pro Tag
  - kein Nachkaufen bei Verlust (keine zweite Position, kein Martingale)
  - **Not-Aus**: stoppt sofort alles, schließt eine offene Position und sperrt
    den Handel, bis „Not-Aus aufheben“ ausdrücklich bestätigt wird
- **Beobachten statt selbst handeln**: Es gibt bewusst keinen Kaufen/Verkaufen-
  Bereich. Die App handelt automatisch nach der Strategie; du schaust zu und
  kannst nur eingreifen (Position schließen, Not-Aus, Einstellungen).

## Ehrliche Anzeigen (nichts erfunden)

- **Hoch / Tief / Volumen / Änderung** werden aus den vorhandenen Kerzen
  berechnet. 300 Kerzen decken bei 1 Minute etwa 5 Stunden ab, bei 5 Minuten
  24 Stunden. Deshalb steht in der Preiszeile z. B. „5,0H Hoch“ oder
  „24H Hoch“ – je nachdem, wie viel die Daten wirklich abdecken.
- **Marktstimmung (Halbkreis)** wird aus zwei vorhandenen Indikatoren
  berechnet: RSI (Abstand zu 50) und Abstand EMA 9 zu EMA 21, je zur Hälfte.
  Das Ergebnis ist eine Einordnung von „Stark bearish“ bis „Stark bullisch“,
  keine Vorhersage. Bei zu wenig Kerzen steht dort „Keine Daten“.
- **KI-Bereich**: Bei der Regelstrategie steht dort die berechnete Begründung
  (z. B. „Abwarten: Aufwärtstrend aktiv, RSI 58,2“) und der nächste Schritt. Bei
  der lokalen KI (LM Studio) zeigt der Bereich die echte KI-Antwort: Aktion
  (KAUF / VERKAUF / HOLD), Konfidenz, die Begründung der KI und warum die App
  nicht handelt (z. B. „Abgelehnt: Risiko-Limit erreicht“, „Abgelehnt: Konfidenz
  unter Schwelle“ oder „LM Studio nicht erreichbar“). Erfinden tut die App
  nichts: Steht keine Antwort vor, wird das klar gesagt.
  Der Umschalter auf Echtgeld aus dem Design-Nachtrag ist nicht Teil dieser
  Phase; die App läuft ausschließlich im Testmodus mit Spielgeld.

## Start unter Windows

1. Python installieren (Version 3.11 oder 3.12) von <https://www.python.org/downloads/windows/>.
   Beim Installieren den Haken **„Add python.exe to PATH“** setzen.
2. Im Projektordner **`run_windows.bat` doppelklicken**.
   - Beim ersten Start wird im Ordner `.venv` eine virtuelle Umgebung angelegt
     und PySide6 sowie pyqtgraph werden installiert (dafür wird Internet gebraucht).
   - Danach startet die App. Beim nächsten Mal entfällt die Installation.
   - Das Skript nutzt zuerst Python über `py -3`, sonst `python`, sonst `python3`. Eine
     vorhandene `.venv` im Ordner wird sofort erkannt und verwendet.

Alternativ per Eingabeaufforderung im Projektordner:

```bat
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe main.py
```

Voraussetzung: Windows 10/11 mit Internetzugang, damit Kerzen und Pakete geladen werden können.

## Lokale KI über LM Studio einrichten (Phase 2a)

Die lokale KI läuft auf demselben PC in **LM Studio** und wird über den dort
eingebauten lokalen Server angesprochen (OpenAI-kompatible Schnittstelle,
Standard `http://127.0.0.1:1234/v1`). Die App nutzt dafür nur die
Python-Standardbibliothek, es kommen keine neuen Pakete dazu. Gehandelt wird
weiterhin nur mit Spielgeld.

Schritt für Schritt auf dem Windows-PC:

1. **LM Studio öffnen** (falls noch nicht installiert: <https://lmstudio.ai> herunterladen und installieren).
2. **Modell laden**: Reiter „My Models“ (Lupe) → ein Modell auswählen, das auf den PC passt,
   und „Load“ drücken. Warten, bis das Modell geladen ist.
3. **Lokalen Server einschalten**: Reiter „Developer“ (früher „Local Server“) → Schalter
   „Start Server“ / „Run“ einschalten. Die Adresse ist dann `http://127.0.0.1:1234/v1`.
4. **In CandlePilot eintragen**: Ansicht „Einstellungen“ → Karte „Strategie & lokale KI (LM Studio)“:
   - **Aktive Strategie**: „Lokale KI (LM Studio)“ wählen.
   - **LM Studio Adresse**: `http://127.0.0.1:1234/v1` (Standard, kann so bleiben).
   - **Modellname**: den Namen des geladenen Modells eintragen, wie er in LM Studio steht
     (z. B. `qwen2.5-7b-instruct`). Leer lassen geht auch: Dann nimmt die App das erste
     geladene Modell.
   - **Zeitlimit pro Anfrage**: z. B. 20 Sekunden (bei langsamen Modellen erhöhen).
   - **Mindest-Konfidenz**: z. B. 0,60. Eine KI-Antwort darunter gilt als HOLD.
5. **Verbindung testen**: Knopf „Verbindung testen“ drücken. Die App meldet darunter
   - grün: „Verbunden · Antwortendes Modell: …“, oder
   - rot: was fehlt, z. B. „LM Studio ist nicht erreichbar … LM Studio öffnen, ein Modell laden
     und den lokalen Server einschalten“ oder „Das Modell … ist nicht geladen“.

So arbeitet die lokale KI:

- Die KI bekommt nur einen kompakten, ehrlichen Marktkontext: Symbol, Zeitrahmen, die letzten
  **abgeschlossenen** Kerzen, EMA-Werte und Abstand, RSI, MACD, Schlusskurs, die offene
  Position (wenn es eine gibt) und die Risiko-Lage. Zukunftsdaten gibt es nicht.
- Die KI antwortet ausschließlich mit JSON: `action` (BUY, SELL oder HOLD), `confidence`
  (0 bis 1) und `reason` (kurze Begründung in einfachem Deutsch).
- Die Antwort ist **nur ein Signal**, nie eine Order. Alle Risiko-Regeln (Einsatz, Stop-Loss,
  Take-Profit, Tagesverlust-Grenze, Trade-Limits, kein Nachkaufen, Not-Aus) prüft die App
  außerhalb der KI – genau wie bei der Regelstrategie. Ein abgelehnter Kauf steht danach
  im KI-Bereich als „Abgelehnt: …“.
- **Harte Leitplanken**: Ungültiges JSON, unklare Antwort, Zeitüberschreitung, Verbindungsfehler
  oder eine Konfidenz unter der Schwelle bedeuten **HOLD** (nicht handeln). Bei ungültiger
  Antwort versucht die App es **genau einmal** erneut; danach gilt HOLD.
- Die Anfrage läuft in einem eigenen Hintergrund-Thread mit Zeitlimit. Die Oberfläche
  friert nicht ein, Abstürze werden abgefangen und als HOLD angezeigt.
- Wenn ein Modell nicht antwortet oder LM Studio nicht läuft, handelt die App einfach nicht
  (die Regelstrategie bleibt in den Einstellungen jederzeit wählbar).

## Ehrlicher Backtest (Phase 2b)

In der linken Leiste unter **Backtest** kannst du die Regelstrategie oder die lokale KI auf
echten historischen Kerzen testen. Es wird weiterhin nur Spielgeld verwendet; der Backtest
fasst das echte Papierkonto nicht an.

Einstellungen: Strategie, Symbol, Zeitrahmen (1m, 5m, 1h, 4h), Zeitraum (1m: 1–7 Tage, 5m: 1–30, 1h: 7–90, 4h: 30–365 Tage),
Slippage je Seite in Prozent und bei der lokalen KI die maximale Zahl der
KI-Prüfungen. Mit „Backtest starten“ läuft alles im Hintergrund (die Oberfläche bleibt
bedienbar), mit „Abbrechen“ bricht man ab. Fortschritt und Status werden angezeigt; ist die
Börse nicht erreichbar, steht die Meldung klar da.

So rechnet der Backtest (dieselben Bausteine wie im Live-Testmodus):

- **Gleiche Regeln**: dieselbe Strategie-Schnittstelle, dasselbe Papierkonto mit Gebühr
  (0,10 % je Seite) und Spread (0,05 %), derselbe Risikomanager mit Einsatz, Stop-Loss,
  Take-Profit, Tagesverlust-Grenze, Stunden-/Tages-Limit und kein Nachkaufen.
- **Ehrliche Ausführung**: Einstieg zum Ask, Ausstieg zum Bid, zusätzlich die eingestellte
  Slippage. Die Strategie sieht zur Kerze i nur die abgeschlossenen Kerzen davor. Ein Signal
  wird erst zur **nächsten** Kerze zu deren **Eröffnungskurs** ausgeführt – nie zum Schlusskurs
  der Signalkerze. Keine Kerze zählt doppelt, es gibt keine Zukunftsdaten.
- **Stop-Loss / Take-Profit** werden mit Hoch und Tief der Kerze geprüft. Treffen beide im
  selben Kerzenbereich, gilt konservativ zuerst der Stop-Loss. Springt der Kurs über den Stop
  hinaus, wird zum Eröffnungskurs gefüllt.
- **Historische Daten** kommen seitenweise von Binance, OKX oder Bybit (automatischer Wechsel).
  Die noch laufende Kerze wird verworfen. Für 1 Minute sind kurze Zeiträume vorgesehen, weil
  die Börsenhistorie dort feiner ist und der Test sonst lange dauert.
- **Lokale KI**: Jede Prüfung ist ein Modellaufruf an LM Studio. Der Backtest warnt vor der
  Dauer und fragt die KI höchstens so oft, wie eingestellt (gleichmäßig über den Zeitraum
  verteilt, nicht bei jeder Kerze). Die Regelstrategie läuft ohne solche Grenze und ist schnell.

Prüfung gegen Selbstbetrug:

- **Training / Test**: Die ersten 70 % des Zeitraums sind Training, die letzten 30 % Test.
  Beide Abschnitte starten mit frischem Papierkonto (Startguthaben) und werden getrennt
  angezeigt. Ein Warnhinweis erscheint, wenn der Testabschnitt deutlich schlechter ist als
  das Training (z. B. aus Gewinn wird Verlust oder weniger als die Hälfte).
- **Walk-Forward**: Der Zeitraum wird in vier Abschnitte geteilt; die späteren drei Abschnitte
  werden nacheinander auf jeweils neuem Konto getestet. Die Tabelle zeigt die Ergebnisse
  je Abschnitt.
- **Anzahl der Varianten**: Es wird genau **1 Variante** getestet – deine aktuellen
  Einstellungen, ohne Parametersuche. So wird verhindert, dass man so lange an Stellschrauben
  dreht, bis die Vergangenheit schön aussieht.
- Weitere Warnhinweise: sehr wenige Trades, oder wenn „einfach halten“ (Buy and Hold) besser war.

Der Bericht zeigt je Abschnitt: Anzahl Trades, Gewinn/Verlust in Euro und Prozent, Win-Rate,
Profitfaktor, Erwartungswert je Trade, maximalen Drawdown, beste Gewinnserie, schlechteste
Verlustserie, Gebühren gesamt, Endkapital und den Vergleich zu **Buy and Hold** über denselben
Zeitraum (mit denselben Kosten). Dazu eine Kapitalkurve (Training, Test, Buy and Hold,
Startguthaben). Ein gutes Backtest-Ergebnis ist keine Garantie für die Zukunft.

## Live-Modus mit Sicherheits-Gate (Phase 3a)

Der Schalter zwischen **Testmodus** (Spielgeld) und **Live-Modus** (Echtgeld) steht in den
Einstellungen im Kasten „Live-Modus (Echtgeld)“. Live ist ab Werk aus und nur möglich, wenn
**alle** Bedingungen erfüllt sind. Der Kasten zeigt jederzeit mit ✓/✗, was schon erfüllt ist
und was noch fehlt:

1. **Börsenschlüssel**: API Key und Secret (bei OKX zusätzlich die API-Passphrase) für Binance
   Spot oder OKX Spot, eingetragen im Kasten „Börsenschlüssel (nur für Live)“. Die Eingabefelder
   sind passwortgeschützt und werden nach dem Speichern geleert. Gespeicherte Schlüssel werden
   nur **maskiert** angezeigt (letzte 4 Zeichen) und nie vollständig zurückgegeben oder geloggt.
   Speicherort: unter Windows **Windows DPAPI** (an das Windows-Benutzerkonto gebunden,
   `secrets.dat`), auf anderen Systemen eine verschlüsselte Datei (nur für Entwicklung/Test).
   **Wichtig: nur API-Schlüssel mit Handelsrechten anlegen, Auszahlungsrechte (Withdrawals)
   NICHT erlauben.**
2. **Bestandener ehrlicher Backtest mit den aktuellen Einstellungen**: Testabschnitt nach Kosten
   positiv, nicht schlechter als Buy and Hold, keine Warnung. Der Backtest muss auf Symbol,
   Zeitrahmen und Strategie der aktuellen Einstellungen laufen; ändert sich eine Einstellung
   (z. B. Einsatz, Stop-Loss, Strategie), ist der Nachweis ungültig und Live wieder gesperrt.
   Unter „Backtest“ steht nach jedem Lauf, ob das Ergebnis für das Gate gilt und was ggf. fehlt.
3. **Ausdrückliche Bestätigung**: Der Dialog „Live-Modus einschalten – echtes Geld“ warnt vor dem
   Risiko und verlangt, dass du **„LIVE“ eintippst**. Der Knopf bleibt bis dahin gesperrt.
4. **Risiko-Limits gesetzt und bestätigt**: Einsatz, Stop-Loss, Take-Profit, Tagesverlust-Grenze,
   Stunden- und Tageslimit müssen gültig sein und im Kasten „Live-Modus“ mit dem Haken
   „Risiko-Limits geprüft und gesetzt“ bestätigt werden. Der Not-Aus bleibt immer sichtbar und
   wirkt unabhängig von KI und Risiko-Regeln – im Live-Modus verkauft er die offene Position
   sofort an der Börse.

Zusätzlich darf keine offene Papier-Position bestehen. Zurück in den Testmodus geht es nur,
wenn keine Live-Position mehr offen ist (sonst zuerst „Position schliessen“ oder Not-Aus nutzen).
Ein versehentliches Umschalten ist ausgeschlossen: Einschalten nur über Checkliste + „LIVE“
tippen, Ausschalten nur mit Rückfrage.

**Im Live-Modus**: Die App sendet echte **Spot-Market-Orders** (Kauf und Verkauf) über die
Börsen-API, Betrag wie eingestellt (klein, z. B. 1 €, als Quote-Betrag in USDT gesendet – der
Kursunterschied EUR/USDT wird nicht umgerechnet). Eine Order geht nur raus, wenn Strategie bzw.
KI **und** die Risiko-Prüfung zustimmen. Gebucht werden die echten Fills der Börse (Menge und
Durchschnittspreis); Stop-Loss und Take-Profit richten sich nach dem echten Einstiegspreis.

**Abgleich und Fehler**: Beim Einschalten und nach jedem Start (wenn Live aktiv war) gleicht die
App die lokale Position mit dem echten Bestand an der Börse ab: bestätigt, übernimmt eine dort
vorhandene Position (kein Doppelkauf) oder schließt lokal, wenn extern verkauft wurde. Klappt
der Abgleich nicht, wird nicht gehandelt. Bei einem Börsenfehler oder einer Zeitüberschreitung
gibt es eine klare Meldung, **keinen blinden Wiederholungsversuch** und keine Phantom-Buchung;
die Position bleibt konsistent und der nächste Abgleich klärt den Stand.

**Audit-Protokoll**: Jede KI-Entscheidung (bei der Regelstrategie jedes Signal), jede
Risiko-Ablehnung, jede Order (Papier und Live), jeder Moduswechsel, jeder Not-Aus, jeder
Abgleich und jede Schlüsseländerung werden mit Zeit, Modus, Ergebnis und Begründung als JSON-Zeile
in `audit.jsonl` gespeichert (Schlüssel nie im Protokoll). In der App steht das Protokoll unten
in der Ansicht **Historie**.

**Börsen-Anbindung**: Binance Spot (`/api/v3/order`, `/api/v3/account`) und OKX Spot
(`/api/v5/trade/order`, `/api/v5/account/balance`), nur Standardbibliothek (urllib, HMAC).
Getestet ist der komplette Weg mit lokalen Fake-Börsen (siehe Tests); ein echter Live-Lauf mit
echten Schlüsseln ist ausdrücklich **nicht** Teil dieses Schritts.


## Trading-Gehirn: Strategien, Kosten und Schutzregeln

Nach einer unabhängigen Gewinn-Recherche (Kosten, kurze Zeitrahmen, LLM-Studien) wurde das
Trading-Gehirn umgebaut. **Es gibt keine Gewinnversprechen** – die App warnt stattdessen klar,
wenn Einstellungen wahrscheinlich ein Verlustgeschäft sind, und handelt lieber gar nicht.

### Strategien (alle wählbar, alle im ehrlichen Backtest mit Gebühren, Spread, Slippage)

| Strategie | Idee | Trades | Ausstieg |
|---|---|---|---|
| **Trend/DCA (EMA-200-Filter)** – Standard | Kauft nur, wenn der Kurs über der EMA 200 liegt (200er-Trend, auf 4h ≈ 200-Tage-Filter), höchstens einmal pro 24 h; darunter wird verkauft und Cash gehalten. | sehr wenige | Verkauf unter EMA 200; Stop-Loss 8 % als Sicherheitsnetz, **kein festes Ziel** |
| **4h-Donchian-Breakout** | Kauf beim Ausbruch über das 20-Kerzen-Hoch (4h), Stop 2,5 × ATR(14), Trailing-Ausstieg 3 × ATR unter dem Hoch oder Bruch unter das 10-Kerzen-Tief. | wenige | Trailing-Stop, 10-Kerzen-Tief, ATR-Stop |
| **Regelstrategie (EMA 9/21 + RSI)** | Bisherige Regelstrategie, unverändert wählbar. | je nach Einstellungen | Signal, Stop, Take-Profit |
| **Lokale KI (LM Studio)** | Bisherige KI-Strategie, bleibt als Signalgeber wählbar. | – | KI-Signal, Stop, Take-Profit |

Die 4h-Donchian- und Trend/DCA-Signale bringen ihren Stop-Loss selbst mit (`stop_pct`) und
verzichten auf ein festes Take-Profit-Ziel (`take_pct = 0` → die Take-Profit-Prüfung ist aus,
die Oberfläche zeigt „– (Trailing/Strategie)“).

### KI als Veto (Standard an)

Die KI ist **kein Signalgeber mehr für Regelstrategien**, sondern ein Veto: Ein geplanter Kauf
der Regelstrategien wird nur ausgeführt, wenn die lokale KI (LM Studio) mit
`{"allow": true, "reason": "..."}` zustimmt. Veto-Regeln:

- `allow = false` → Kauf verhindert, Begründung der KI wird übernommen.
- Kein/ungültiges JSON, `allow` kein true/false, Server nicht erreichbar, Timeout → Veto
  („ungültige KI-Antwort“).
- **Modellwechsel** gegenüber dem ersten erfolgreichen Check → Veto („Modellwechsel erkannt“).

Wichtig: Ist „KI als Veto“ an und LM Studio läuft nicht, wird **kein Kauf** ausgeführt
(„Kein Trade: KI-Veto – ungültige KI-Antwort – …“). Das ist gewollt (Regel „bei ungültiger
KI-Antwort nicht handeln“). Wer ohne KI nach Regeln handeln will, entfernt den Haken
„KI als Veto“ in den Einstellungen. Jede Ablehnung steht im Audit-Protokoll
(`risk_reject`, `blocked`) und in der Oberfläche (KI-Ansicht: „Kein Trade: Grund“).

### Schutzfilter („nicht handeln“, Standard an)

Vor jedem Kauf der neuen Strategien prüfen `candlepilot/filters.py` und die Strategien:

- **Dünne Stunden**: 2–5 Uhr UTC (kaum Umsatz, hohe Kosten).
- **Spread zu hoch**: Spread über `max_spread_pct` (Standard 0,20 %).
- **Verlustserie**: nach 2 Verlusten in Folge Pause (`loss_streak_pause`, 0 = aus).
- **Chop / ATR zu niedrig**: ATR(14) unter `min_atr_pct` (Standard 0,20 % vom Kurs).
- **Preis unter EMA 200**: Abwärtstrend, kein Kauf (Strategien/Filter).

Jeder Grund erscheint als „Kein Trade: …“ in der KI-Ansicht und im Audit-Protokoll.

### Kostenquote und Warnungen

Im Backtest-Bericht und in den Einstellungen (Karte „Strategie & lokale KI“) steht:

- **Kosten je Hin-und-Rück-Trade** = 2 × Gebühr + Spread + 2 × Slippage
  (Standard: 0,25 % = 2 × 0,10 % + 0,05 %).
- **Anteil am Stop-Loss-Risiko** = Kosten / Stop-Loss (Standard: 0,25 % / 0,60 % = **42 %**).
- **Nötige Trefferquote (Gewinnschwelle)** = (Stop + Kosten) / (Stop + Ziel)
  (Standard: (0,60 + 0,25) / 1,60 = **53,1 %** statt 37,5 % ohne Kosten).

Klare Warnhinweise (rot in den Einstellungen, im Backtest-Bericht): Kosten ≥ 25 % des
Stop-Loss-Risikos, Gewinnschwelle ≥ 56 % (bzw. ≥ 50 % bei Stop < 1,5 %), Stop < 1,5 % auf
1m/5m/15m („kleiner als das normale Marktrauschen“), ≥ 10 Trades pro Stunde erlaubt.
Die Standardwerte (Einsatz 1 €, Stop 0,60 %, Ziel 1,00 %) werden deshalb **ausdrücklich als
wahrscheinliches Verlustgeschäft markiert** (42 % Kostenanteil, 53,1 % Gewinnschwelle; auf 1m/5m
zusätzlich die Warnung „Stop kleiner als das Marktrauschen“). Deshalb sind ab Werk **Trend/DCA auf 4h** und
**KI als Veto** voreingestellt.

### Mindestordergröße im Live-Gate und vor jeder Order

- `exchange.py`: `min_order_info(symbol)` liest bei Binance (`exchangeInfo`: LOT_SIZE, NOTIONAL)
  und OKX (`instruments`: minSz, lotSz) Mindestmenge, Schrittweite und Mindestnotional
  (Richtwert 5 USDT).
- Das Live-Gate hat den Punkt **„Mindestordergröße“**: Ist der Einsatz zu klein, steht dort z. B.
  „Einsatz 1,00 € liegt unter der Mindestordergröße der Börse (5,00 USDT). Für Live bitte
  Einsatz auf mindestens 5,00 € erhöhen.“ und Live bleibt gesperrt. Auch `activate_live`
  fragt die Börsen-Info ab und sperrt.
- Vor **jeder** Live-Kauforder prüft die Engine erneut Notional **und** Mindestmenge
  (Einsatz / Kurs ≥ min_qty). Ist der Einsatz zu klein, wird **keine Order** gesendet
  („Kein Trade: …“, Audit `risk_reject`). Getestet mit Fake-Börsen.

### Standardwerte nach ehrlichem Vergleich (OKX-Daten, Stand 18.12.2026)

Verglichen mit `tools/compare_strategies.py` auf echten OKX-Kerzen: BTC/USDT und ETH/USDT,
4h über 540 Tage (3240 Kerzen) und 1h über 180 Tage (4320 Kerzen), Training = erste 70 %,
Test = letzte 30 %; identische Kosten: Gebühr 0,10 % je Seite, Spread 0,05 %, Slippage 0,10 %
je Seite, Einsatz 10 € je Trade bei 100 € Startguthaben (Ergebnis in % des Kontos).
Rohdaten: `tools/strategy_comparison_okx.json`.

**BTC/USDT · 4h** (3240 Kerzen, Test = letzte 30 %, Slippage 0,10 % je Seite)

| Variante | Test nach Kosten | Buy & Hold | Trades | Trefferquote | Profitfaktor | max. Drawdown | Gebühren | Training |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Trend/DCA (EMA-200) | -0.18 % | -27.94 % | 2 | 0.0 % | 0.00 | 0.22 % | 0.040 € | -0.48 % |
| 4h-Donchian-Breakout | -0.51 % | -27.94 % | 2 | 0.0 % | 0.00 | 0.51 % | 0.040 € | -0.23 % |
| EMA 9/21 + RSI (Regel) | -0.64 % | -27.94 % | 24 | 33.3 % | 0.50 | 0.89 % | 0.480 € | -2.32 % |
| Regel + KI-Veto (Standard an) | +0.00 % | -27.94 % | 0 | 0.0 % | – | 0.00 % | 0.000 € | +0.00 % |

**ETH/USDT · 4h** (3240 Kerzen, Test = letzte 30 %, Slippage 0,10 % je Seite)

| Variante | Test nach Kosten | Buy & Hold | Trades | Trefferquote | Profitfaktor | max. Drawdown | Gebühren | Training |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Trend/DCA (EMA-200) | +0.19 % | -14.62 % | 3 | 33.3 % | 1.70 | 1.00 % | 0.060 € | +1.27 % |
| 4h-Donchian-Breakout | -0.50 % | -14.62 % | 2 | 0.0 % | 0.00 | 0.52 % | 0.040 € | +2.58 % |
| EMA 9/21 + RSI (Regel) | -1.60 % | -14.62 % | 32 | 18.8 % | 0.23 | 1.68 % | 0.639 € | -1.60 % |
| Regel + KI-Veto (Standard an) | +0.00 % | -14.62 % | 0 | 0.0 % | – | 0.00 % | 0.000 € | +0.00 % |

**BTC/USDT · 1h** (4320 Kerzen, Test = letzte 30 %, Slippage 0,10 % je Seite)

| Variante | Test nach Kosten | Buy & Hold | Trades | Trefferquote | Profitfaktor | max. Drawdown | Gebühren | Training |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Trend/DCA (EMA-200) | -0.17 % | -43.44 % | 2 | 0.0 % | 0.00 | 0.19 % | 0.040 € | -0.12 % |
| 4h-Donchian-Breakout | -0.53 % | -43.44 % | 4 | 25.0 % | 0.17 | 0.65 % | 0.080 € | -0.33 % |
| EMA 9/21 + RSI (Regel) | -0.88 % | -43.44 % | 27 | 29.6 % | 0.42 | 1.09 % | 0.540 € | -3.24 % |
| Regel + KI-Veto (Standard an) | +0.00 % | -43.44 % | 0 | 0.0 % | – | 0.00 % | 0.000 € | +0.00 % |

**ETH/USDT · 1h** (4320 Kerzen, Test = letzte 30 %, Slippage 0,10 % je Seite)

| Variante | Test nach Kosten | Buy & Hold | Trades | Trefferquote | Profitfaktor | max. Drawdown | Gebühren | Training |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Trend/DCA (EMA-200) | -0.17 % | -35.40 % | 2 | 0.0 % | 0.00 | 0.17 % | 0.040 € | -0.44 % |
| 4h-Donchian-Breakout | -0.44 % | -35.40 % | 4 | 25.0 % | 0.37 | 0.72 % | 0.080 € | -0.44 % |
| EMA 9/21 + RSI (Regel) | -1.04 % | -35.40 % | 29 | 27.6 % | 0.38 | 1.20 % | 0.580 € | -4.27 % |
| Regel + KI-Veto (Standard an) | +0.00 % | -35.40 % | 0 | 0.0 % | – | 0.00 % | 0.000 € | +0.00 % |

**Fazit (ehrlich):** In diesem Zeitraum (überwiegend fallender Markt) war **jede** Variante nach
Kosten leicht negativ – die Regelstrategie EMA 9/21 + RSI am deutlichsten (−0,64 % bis −1,60 % im
Test, 24–32 Trades, viele davon durch Stop-Loss/Spread), Donchian −0,44 % bis −0,53 %,
**Trend/DCA am wenigsten negativ** (−0,18 % bis +0,19 %, 2–3 Trades, kleinster Drawdown).
„Regel + KI-Veto“ handelte gar nicht (0,00 %, LM Studio nicht erreichbar) – das ist kein Gewinn,
sondern Stillstand. Buy and Hold verlor im Testabschnitt −14,6 % bis −43,4 %.
**Standard im Testmodus ist daher Trend/DCA (EMA-200-Filter) auf 4h** – nicht weil sie Gewinn
verspricht, sondern weil sie die geringsten Kosten und den kleinsten Drawdown hatte und im
Testzeitraum am besten abschnitt. Donchian bleibt als wählbare Alternative mit wenigen, großen
Trades erhalten; die EMA/RSI-Regel bleibt für eigene Tests wählbar, ist aber klar als
kostenintensiv gekennzeichnet. **Keine dieser Zahlen ist eine Garantie für die Zukunft.**

### Zeitrahmen

Neu: **1h** und **4h** (Buttons oben, Backtest-Zeiträume 1h: 7–90 Tage, 4h: 30–365 Tage).
OKX erhält „1H“/„4H“, Bybit „60“/“240“, Binance „1h“/„4h“. 1m/5m bleiben erhalten.

### Vergleich selbst starten

```bash
.venv/bin/python tools/compare_strategies.py --json-out vergleich.json
```

Nur öffentliche OKX-Kerzen, keine Schlüssel, keine Orders. Für Tests: `candlepilot/compare.py`
liefert dieselbe Tabelle für beliebige Kerzen (getestet in `tests/test_trading_brain.py`).

## KI-Lernrunde: Wissen, Journal, Lektionen und Vortraining

Die lokale KI (LM Studio) ist kein Hellseher und kein Alpha – sie bekommt jetzt festes Wissen,
Prüfschritte, Kontext und Lektionen aus ehrlichen Ergebnissen. Alles davon ist im Prompt sichtbar
und nicht abschaltbar (`candlepilot/learning.py`, `candlepilot/pretrain.py`).

### Was die KI im System-Prompt hat

- **Fester Wissensblock:** Kosten 0,25–0,35 % pro Roundtrip, Kosten fressen enge Stops und
  kurze Zeitrahmen verlieren, 4h-Donchian-Breakout mit weiten ATR-Stops und Trailing ist die
  einzige belegte aktive Chance, Halten/DCA mit EMA-200-Trendfilter ist für kleine Konten am
  besten, LLM ist Veto und Begründung, nicht Renditequelle. Dazu typische Anfängerfehler
  (zu oft handeln, zu enge Stops, Verluste nachkaufen, Hebel, Grid, Martingale, Rache-Trades,
  Gebühren ignorieren, Signale ohne Kontext), die Strategieübersicht der App und die Regeln,
  wann nicht gehandelt wird (Chop/ATR zu niedrig, Spread zu hoch, 2–5 Uhr UTC, Verlustserie,
  Modellwechsel, ungültige KI-Antwort).
- **Selbstfrage vor jeder Antwort:** „Was braucht man hier noch, um den meisten Gewinn zu
  erzielen, und was spricht dagegen?“ und die Prüfschritte Marktlage, Trend (EMA 200),
  ATR/Spread, offene Position, Tagesverlust und letzte Ergebnisse.
- **Strukturierter Marktkontext bei jedem Aufruf:** Symbol, Zeitrahmen, letzte Kerzen mit
  Struktur/Trend/ATR/Spread, EMA-200-Lage, Kosten hin und zurück, aktuelle Position,
  heutige Trades, Tagesergebnis, letzte 5 Trade-Ergebnisse, aktives Modell, Uhrzeit (UTC) und
  geplante Signale der Regelstrategie (nur lesend für den KI-Kontext).

### Journal und Lektionen

Jeder Trade (Test und Live), jede Ablehnung (Schutzfilter, Risiko, Mindestorder), jedes
KI-Veto und seine spätere Auswertung (nach 12 Kerzen: Kurs gefallen = Veto richtig, gestiegen =
Veto falsch, also verpasste Chance) sowie jede Vortraining-Prognose werden in
`journal.jsonl` gespeichert: Zeit, Modus, Art, Strategie, Symbol, Zeitrahmen, Aktion, Grund,
Ergebnis (€/%), Dauer, Konfidenz und Kontext.

Daraus werden automatisch höchstens 6 kurze Lektionen berechnet: Vortraining-Fehlerbilder
(z. B. niedriger ATR, fallende Trends), Veto-Trefferquote, KI-Trades, Trefferquote nach
2 Verlusten in Folge, beste/schwächste Uhrzeit (UTC), Profitfaktor der Strategie und die
letzten 20 Trades. Sie stehen im Prompt und in der Ansicht **Journal** (Liste mit Filtern
nach Strategie und Ergebnis, Kachel mit aktuellen Lektionen und Vortraining).

### Vorsichtsmode bei häufig falscher KI

Wird das KI-Veto oft falsch (mindestens 3 geprüfte Fälle, ≥ 50 % falsch) oder laufen die
letzten KI-Trades schlecht (mindestens 5 Trades, Trefferquote < 35 %), verlangt das Veto
zusätzlich `allow: true` **und** eine KI-Konfidenz ≥ 0,75; sonst bleibt es beim „Kein Trade“.
Die App sagt das klar im Prompt („VORSICHT AKTIV …“) und in der Ansicht Journal an.

### KI-Vortraining (nur Testmodus)

Auf der Ansicht **Journal** startbar: Die App lädt alte Kerzen, die KI sieht nur Kerzen bis
Zeitpunkt T (keine Zukunft) und prognostiziert die nächste Bewegung über 4 Kerzen
(`up`/`down`/`sideways` mit Konfidenz und Begründung). Danach Vergleich mit dem tatsächlichen
Verlauf. Läuft im Hintergrund, Fortschritt sichtbar, abbrechbar – der Stand (`pretrain.json`)
wird nach jeder Prognose gespeichert, ein Neustart setzt fort. Aus Fehlern entstehen Lektionen
(„Bei niedrigem ATR …“, „In fallenden Trends …“, „Bei hoher Konfidenz …“). Die Anzeige nennt
ehrlich Prognosen, Trefferquote, Zufall (33,3 % bei drei Richtungen), Mehrheitsrichtung und
Buy&Hold-Anteil; ungültige oder kaputte Modellantworten werden gezählt und brechen nichts ab.
Ohne laufendes LM Studio oder mit schwachem Modell ist die Trefferquote meist nahe Zufall –
das ist das ehrliche Ergebnis, keine Gewinnzusage. In der Testsuite läuft nur ein Fake-Modell.

### LM-Studio-Schnittstelle (Stand für die Auto-Modellwahl)

`LmStudioClient` nutzt `http://127.0.0.1:1234/v1`: `GET /v1/models` zum Prüfen/Modellnamen und
`POST /v1/chat/completions` für Anfragen. Seit der Modell-Automatik nutzt die App zusätzlich `GET /api/v0/models` und die
`lms`-CLI (siehe Abschnitt „KI-Modell automatisch einrichten und wählen“).

## KI-Modell automatisch einrichten und wählen

Einstellung **„KI-Modell automatisch wählen“** (Standard an, `lm_auto_model`). Die Karte **„KI-Modell“**
in der Ansicht KI zeigt Status, gewähltes Modell mit Begründung, Größe/Quantisierung/Kontext,
lms-CLI-Pfad, letzten Test und Fortschritt.

- **Erkennen:** `GET http://127.0.0.1:1234/api/v0/models` (Typ, Quantisierung, geladen/nicht geladen,
  Kontextlänge, Größe) mit Rückfall auf `GET /v1/models`. Erkannt werden: LM Studio nicht erreichbar,
  kein Modell geladen, nur ungeeignete Modelle, Embedding-Modelle (ausgeschlossen),
  Reasoning-Modelle (markiert, nur mit Vorsicht, Antwort soll reines JSON sein).
- **Auswahl (`choose_model`):** Embedding-Modelle und Modelle mit weniger als ca. 8k Kontext werden
  ausgeschlossen. Ein bereits geladenes geeignetes Modell wird bevorzugt. Sonst gewinnt das größte
  Instruct-Modell, das in den Speicher passt (GPU-Speicher bevorzugt, sonst halber RAM; unter Windows
  RAM über die System-API, GPU-Speicher über `nvidia-smi`; für Tests per Umgebungsvariablen setzbar).
  Instruct-Modelle ohne Reasoning gehen vor Reasoning-Modellen.
- **Automatisch einrichten:** startet bei Bedarf den Server (`lms server start`), lädt das gewählte
  Modell (`lms load <key> --yes`) oder lädt bei fehlendem Modell das empfohlene GGUF-Instruct-Modell
  herunter (`lms get <name> --yes`): Qwen2.5-14B-Instruct-GGUF bei ≥ 16 GB GPU-Speicher, sonst
  Qwen2.5-7B-Instruct-GGUF, sonst Qwen2.5-3B-Instruct-GGUF. Danach folgt ein echter Veto-Testaufruf;
  bei ungültiger Antwort wird einmal mit klarerer JSON-Aufforderung wiederholt, danach das nächste
  geeignete Modell versucht. Der Download läuft im Hintergrund mit Fortschritt und ist abbrechbar.
- **lms-CLI-Pfade:** `CANDLEPILOT_LMS_CLI` (falls gesetzt), `%USERPROFILE%\.lmstudio\bin\lms.exe`,
  `%LOCALAPPDATA%\LM Studio\...`, `C:\Program Files\LM Studio\lms.exe`, `lms` im PATH. Befehle:
  `lms status`, `lms ls --json`, `lms server start`, `lms load ... --yes`, `lms get ... --yes`.
  Fehlt die CLI, erscheint ein klarer Hinweis mit Anleitung, wie man das Modell in LM Studio lädt.
- **Regel Modellwechsel:** Das KI-Veto merkt sich das erste antwortende Modell. Antwortet später ein
  anderes Modell, bleibt es beim Veto („Modellwechsel erkannt“). Erst eine bewusste Auswahl oder
  erfolgreiche Einrichtung setzt die Freigabe auf das neue Modell zurück.
- **Banner:** Bei aktivem Veto/KI-Strategie und fehlendem oder nicht erreichbarem Modell steht oben
  „KI nicht erreichbar: kein Handel, bis ein Modell geladen ist“ mit Knopf „Automatisch einrichten“.
  Die App prüft beim Start und alle 3 Minuten; der Zustand wird nur bei Änderung neu gesetzt.

## Bedienung

- Links in der Icon-Leiste die Ansicht wählen; aktive Ansicht mit Cyan-Balken.
- In der Preiszeile Symbol und Zeitrahmen (1m/5m) wählen.
- Im Chart: Mausrad zoomt, Ziehen verschiebt die Ansicht; ein Doppelklick ins
  Chart holt die Ansicht zurück ans Kurs-Ende.
- **Not-Aus** wirkt sofort und ohne Rückfrage. Zum Freigeben noch einmal
  drücken und bestätigen.
- Ein **Symbolwechsel bei offener Position** fragt nach und schließt die
  Position vorher zum letzten Kurs.
- „Position schliessen“ gibt es auf der schwebenden Karte im Chart und in der
  Ansicht „Positionen“. „Papierkonto zurücksetzen“ steht in den Einstellungen
  (nur im Testmodus, ohne offene Position und nicht im Not-Aus).
- **Fehlerhafte Eingaben** werden mit klarer Meldung abgelehnt und nicht übernommen:
  ungültige LM-Studio-Adresse (z. B. mit Leerzeichen, falschem Protokoll oder ohne Host),
  Schlüssel mit Leerzeichen/Sonderzeichen oder zu lang, OKX ohne Passphrase, leere Schlüsselfelder.
  Eine kaputte `config.json` wird beim Start repariert (Werte auf zulässige Bereiche begrenzt,
  unlesbare Werte auf Standard), kaputte Zeilen in `audit.jsonl` werden übersprungen.
- **Schließen mit offener Live-Position**: Die App fragt nach – Position vorher verkaufen,
  trotzdem schließen (wird protokolliert) oder abbrechen. Klappt der Verkauf nicht, bleibt das
  Fenster offen und zeigt eine Warnung. Auch ein Symbolwechsel mit offener Position wird
  abgebrochen, wenn der Verkauf scheitert.
- Im **Live-Modus** kann das Papierkonto nicht zurückgesetzt werden; ein Einstellungsfehler
  (z. B. gesperrte Datei) stürzt nicht ab, sondern wird im Audit-Protokoll vermerkt und in der
  Kopfzeile als „Einstellungen nicht gespeichert“ angezeigt.
- In der Ansicht **Historie** bleiben bei 1200 px Fensterbreite alle Kacheln und alle Spalten
  des Handelsprotokolls sichtbar (Protokoll über die volle Breite, Ergebnis pro Tag und
  Audit-Protokoll darunter).

## Wo werden die Daten gespeichert?

Im Ordner `%APPDATA%\CandlePilot`:

- `config.json` – Einstellungen (Risiko, Symbol, Zeitrahmen, Modus, Börse; **keine Schlüssel**)
- `trades.json` – Handelsprotokoll (Papier- und Live-Trades mit echten Fills)
- `state.json` – Not-Aus-Zustand und die letzten Signale für das Chart
- `audit.jsonl` – Audit-Protokoll (eine JSON-Zeile pro Ereignis, nie Schlüssel)
- `secrets.dat` – verschlüsselte Börsenschlüssel (Windows DPAPI bzw. Entwicklungs-Verschlüsselung)
  und ggf. `secrets.key` (nur außerhalb von Windows)

Kontostand und Protokoll werden beim Start wiederhergestellt. „Papierkonto
zurücksetzen“ löscht Protokoll und Signale und setzt das Guthaben auf 100 €
zurück (nur im Testmodus und ohne offene Position).

**Updates** liegen neben der App, nicht im Datenordner: `app-versions/<version>/` (entpackte
Versionen, alte bleiben als Rückfall liegen), `current.json` (Zeiger auf die aktive Version)
und `launcher.py` (Start mit Rückfall). Nur ein vorgemerktes Update (
„Update wird beim nächsten Start installiert“) wird kurzzeitig im Datenordner unter
`updates/` abgelegt und nach der Installation wieder gelöscht. Einstellungen, Schlüssel,
Trades und Audit bleiben bei einem Update unverändert.

## Update-Funktion

CandlePilot kann sich selbst aktualisieren, aber **nur von freigegebenen Releases** der
Update-Quelle (Standard: `https://github.com/vEBxx/candlepilot`). Die App lädt nichts hoch
und installiert nie stillschweigend etwas.

**Ablauf Schritt für Schritt:**

1. **Prüfen**: Knopf „Nach Updates suchen“ in den Einstellungen (und beim Start höchstens
   einmal täglich automatisch, ohne Popup). Gelesen wird die neueste **veröffentlichte**
   Release (`/releases/latest`); Entwürfe (Drafts) und Vorabversionen (Prereleases) werden
   ignoriert. Versionen werden sauber verglichen (`1.10.0` > `1.9.0`). Anzeige:
   „Alles aktuell (Version X)“ oder „Update verfügbar: X → Y“ mit den Hinweisen aus der
   Release-Beschreibung. Netzwerkfehler, kein Internet, 404 und Rate-Limit ergeben eine
   klare Meldung; die App stürzt nicht ab. Der Zeitpunkt der letzten Prüfung steht in den
   Einstellungen (und in `config.json` als `update_last_check`).
2. **Sicherheitsprüfung vor der Installation**: Die Update-Beschreibung
   `candlepilot-update.json` nennt Version, Download-Adresse, SHA-256 und Größe. Erlaubt sind
   nur `https://github.com/…` (inkl. GitHub-Download-Hosts) oder die eingestellte Quelle;
   `http://` ist nur für lokale Test-Server auf `127.0.0.1`/`localhost` erlaubt. Das ZIP wird
   mit Fortschritt geladen (Abbrechen möglich, max. 50 MB). Danach gilt: Größe und SHA-256
   müssen exakt stimmen, die Version muss neuer sein (kein Downgrade), das ZIP muss gültig
   sein, darf keine Pfad-Ausbrüche (`../`, absolute Pfade, Backslashes) und keine
   symbolischen Links enthalten (max. 500 Dateien, entpackt max. 200 MB), die Pflichtdateien
   (`main.py`, `candlepilot/__init__.py`, `candlepilot/version.py`, `candlepilot/health.py`,
   `candlepilot/app.py`) müssen vorhanden sein und die Version im Paket muss zur
   Ankündigung passen. Optional kann eine Signaturdatei `candlepilot-update.json.sig`
   (SHA-256 der Beschreibung) mitgegeben werden; sie wird zusätzlich geprüft.
3. **Bestätigung**: Ist alles in Ordnung, fragt der Dialog „Update auf Version Y installieren?“
   mit „Nein, nicht jetzt“ / „Jetzt auf Y installieren“. „Nein“ ändert nichts.
4. **Vormerken statt installieren**: Bei aktivem Live-Handel, offener Live-Position oder
   offener Papier-Position wird **nicht** installiert. Das geprüfte Paket wird im Datenordner
   vorgemerkt (`updates/pending.json` + `pending.zip`), die Oberfläche zeigt „Vorgemerkt:
   Update auf Version Y – wird beim nächsten Start installiert“. Beim nächsten Start
   installiert die App das vorgemerkte Update (mit denselben Prüfungen) und meldet das
   Ergebnis.
5. **Installieren**: Das Paket wird in einen neuen Ordner `app-versions/<version>/` neben der
   App entpackt. Dann läuft der **Health-Check**: `python main.py --health-check` startet die
   neue Version kurz ohne Oberfläche; sie muss sich mit `{"ok": true, "version": "<version>"}`
   melden. Erst danach wird der Zeiger `current.json` atomar umgeschaltet
   (`current` = neue Version, `previous` = bisherige Version). Schlägt der Health-Check fehl
   oder ist das Paket fehlerhaft, wird der Entwurfsordner gelöscht und die **alte Version
   bleibt aktiv**. Die vorherige Version bleibt als Rückfall liegen und wird nicht gelöscht.
   Einstellungen, Schlüssel, Trades, Zustand und Audit-Protokoll bleiben unangetastet im
   Datenordner des Nutzers (`%APPDATA%\CandlePilot`). Die neue Version läuft beim nächsten
   Start.
6. **Launcher und Rückfall**: `run_windows.bat` startet `launcher.py`. Der Launcher liest
   `current.json`, startet die dort eingetragene Version (`app-versions/<version>/main.py`)
   und wartet auf ihr Ende. Beendet sich die neue Version innerhalb von 30 Sekunden mit
   einem Fehler, schaltet der Launcher **einmal** auf die vorherige Version zurück und
   leert dabei `previous` (kein Endlos-Hin-und-Her). Ohne `current.json` (Entwicklung) startet
   `python main.py` bzw. der Launcher direkt `main.py` im Projektordner.

Die Update-Oberfläche steht in den Einstellungen (Karte „Updates“): Version, letzte Prüfung,
änderbare Update-Quelle (für Tests mit lokalem Server), Knopf „Nach Updates suchen“,
Statusmeldungen, Fortschrittsbalken, „Download abbrechen“, „Update herunterladen &
installieren …“ und der Vormerken-Hinweis. Jede Prüfung, Vormerkung, Installation und jeder
Fehler steht im Audit-Protokoll (Ereignis „Update“).

### Wie ein Release aussehen muss

Eine veröffentlichte GitHub-Release (Tag `v1.2.0`, **weder Entwurf noch Prerelease**) enthält:

- `candlepilot-update.json` – die Update-Beschreibung:

  ```json
  {
    "version": "1.2.0",
    "url": "https://github.com/vEBxx/candlepilot/releases/download/v1.2.0/candlepilot-1.2.0.zip",
    "sha256": "<64 hexadezimale Zeichen, SHA-256 des ZIP-Pakets>",
    "size": 128619,
    "notes": "Kurze Hinweise (optional; sonst wird die Release-Beschreibung angezeigt)"
  }
  ```

- `candlepilot-1.2.0.zip` – das Update-Paket mit `main.py`, `launcher.py`,
  `run_windows.bat`, `requirements.txt` und dem Ordner `candlepilot/` (ohne Daten, Tests,
  `__pycache__`, `.venv`). Im ZIP muss `candlepilot/version.py` die neue Version enthalten.
- optional `candlepilot-update.json.sig` – eine Zeile mit dem SHA-256 der Datei
  `candlepilot-update.json`. Ist die Datei vorhanden, prüft die App sie zusätzlich.

### Wie man ein Release veröffentlicht (nur nach Freigabe)

1. Version in `candlepilot/version.py` erhöhen (z. B. auf `1.2.0`), alle Tests laufen lassen.
2. Paket bauen: `.venv\Scripts\python.exe tools\build_release.py --notes "Was ist neu?"`
   (erzeugt `dist\candlepilot-1.2.0.zip`, `dist\candlepilot-update.json`, mit `--signature`
   zusätzlich die `.sig`-Datei; die Ausgabe zeigt SHA-256 und Download-URL).
3. Auf GitHub unter https://github.com/vEBxx/candlepilot/releases eine neue Release mit Tag
   `v1.2.0` anlegen, **nicht** als Entwurf und **nicht** als Prerelease, die drei Dateien
   anhängen und veröffentlichen. Das macht nur der Projektleiter nach bestandenem Test.
4. Die App findet die Release über `releases/latest`; Entwürfe und Vorabversionen werden nie
   installiert. Ohne Freigabe bleibt die alte Version aktiv.

## Tests

Die Logik (Indikatoren inkl. MACD, Strategie inkl. Begründung, Papierkonto,
Risiko-Regeln, Engine, Statistik, Markt-Kennzahlen, Marktstimmung,
Marktdaten-Auswertung, lokale KI inkl. Leitplanken, Backtest inkl. Kosten, Risiko-Regeln,
Kennzahlen, Trainings-/Testtrennung, Walk-Forward und KI-Aufruflimit, Schlüsselspeicher und
Maskierung, Live-Gate, Moduswechsel, Live-Order-Weg mit Fake-Börse und Abgleich)
ist ohne Oberfläche testbar. Die KI-Tests, Backtest-Tests, Live-Tests und Update-Tests nutzen
keine echte Börse, kein echtes LM Studio und **kein echtes GitHub**: die Börsen-Clients laufen
gegen lokale Fake-Server auf 127.0.0.1, die Engine gegen eine Fake-Börse auf Client-Ebene und
die Update-Funktion gegen einen lokalen Fake-Update-Server (http.server) – **keine echten
Börsenaufrufe, keine echten GitHub-Aufrufe, keine echten Schlüssel**. Insgesamt sind es 449
Tests (201 bisherige + 63 Phase-3a + 20 Robustheits- und Eingabe-Prüftests in
`tests/test_hardening.py` + 45 Update-Tests in `tests/test_updater.py` + 47 Tests für das
Trading-Gehirn in `tests/test_trading_brain.py` + 36 Tests für die KI-Lernrunde in
`tests/test_ai_learning.py` + 37 Tests für die automatische Modellwahl in `tests/test_model_auto.py`,
jeweils mit Fake-Modell, Fake-Server und Fake-lms-CLI).

```bat
.venv\Scripts\python.exe -m unittest discover -s tests -t .
```

Unter Linux/macOS entsprechend `.venv/bin/python -m unittest discover -s tests -t .`.

## Projektaufbau (kurz)

- `candlepilot/version.py` – zentrale Versionsnummer der App (eine Quelle für Titel, Einstellungen, Update-Prüfung)
- `candlepilot/updater.py` – Update-Funktion: Release prüfen, SHA-256/Größe/ZIP-Struktur prüfen, laden, Health-Check, Installation, Vormerken
- `candlepilot/health.py` – kurzer Selbsttest ohne Oberfläche (`python main.py --health-check`)
- `launcher.py` – Start über `current.json` mit einmaligem Rückfall auf die vorherige Version
- `tools/build_release.py` – baut Update-ZIP + `candlepilot-update.json` (für Veröffentlichungen)
- `candlepilot/engine.py` – verbindet Marktdaten, Strategie, Risiko und Konto
- `candlepilot/strategy.py` – Strategie-Schnittstelle (`on_candles`, `explain`) und Fabrik `create_strategy`
- `candlepilot/lmstudio.py` – lokale KI: LM-Studio-Client (urllib), JSON-Prüfung, Marktkontext, `LmStudioStrategy`
- `candlepilot/backtest.py` – ehrlicher Backtest: Ausführung mit Kosten und Slippage, Kennzahlen, Training/Test, Walk-Forward, Backtest-Signatur und Gate-Prüfung
- `candlepilot/secrets.py` – sicherer Schlüsselspeicher (Windows DPAPI / verschlüsselte Datei), Maskierung
- `candlepilot/exchange.py` – Börsen-Client für Binance Spot und OKX Spot (echte Market-Orders, Kontostand)
- `candlepilot/live.py` – Sicherheits-Gate, Moduswechsel (an/aus/wiederherstellen), Risiko-Limit-Prüfung
- `candlepilot/audit.py` – Audit-Protokoll als JSON-Zeilen (`audit.jsonl`)
- `candlepilot/risk.py`, `account.py`, `stats.py`, `market.py` – Regeln, Konto, Statistik, Markt-Kennzahlen
- `candlepilot/market_data.py` – Binance / OKX / Bybit mit automatischem Wechsel
- `candlepilot/ui/` – Terminal-Oberfläche (`main_window.py`, `chart.py`, `widgets.py`, `ai_panel.py`, `live_dialog.py`, `theme.py`)

## Strategie-Schnittstelle

Die Strategie ist über eine schmale Schnittstelle austauschbar:

- `candlepilot/strategy.py`: Klasse `Strategy` mit `on_candles(candles) -> Signal | None`,
  `explain(candles) -> StrategyInsight` (Begründung für den KI-Bereich) und optionalen
  Haken für asynchrone Strategien (`set_context`, `take_pending`, `note_signal_result`).
- `EmaCrossRsiStrategy` ist die Regelstrategie, `LmStudioStrategy` die lokale KI.
- `create_strategy(config)` wählt anhand von `strategy_mode` die Strategie.
- Die Engine (`engine.py`) wertet nur abgeschlossene Kerzen aus, holt KI-Signale mit
  `poll_strategy` ab und prüft vor jedem Kauf alle Risiko-Regeln.

## Grenzen (ehrlich)

- Nur Long-Trades, eine Position gleichzeitig, feste Einsatzhöhe.
- Stop-Loss und Take-Profit lösen zum jeweils aktuellen Kurs aus (kein exakter
  Stop-Preis bei Sprüngen).
- Signale werden nur ab dem Zeitpunkt des App-Starts gehandelt; es werden
  keine Trades aus der Vergangenheit nachgeholt.
- Aktive Quelle ist Binance; falls deren API im Netz nicht erreichbar ist,
  wird automatisch OKX oder Bybit verwendet.
- Live-Modus: nur Spot-Market-Orders bei Binance oder OKX, nur Long, ein Symbol
  gleichzeitig. Der Einsatz wird als Quote-Betrag (USDT) gesendet, nicht in EUR
  umgerechnet. Gebühren rechnet die Börse ab (sie stecken im erhaltenen Betrag
  bzw. werden als Quote-Gebühr gebucht, wenn die Börse sie so ausweist). Die
  Live-Buchhaltung in der App ist eine Schätzung aus den echten Fills; der
  maßgebliche Kontostand steht bei der Börse.
- Bei einer Börsenstörung kann eine Order abgelehnt, verzögert oder nur teilweise
  ausgeführt werden. Die App wiederholt nichts blind; ein Abgleich klärt die
  Position, ein Rest bleibt ggf. offen und muss bei der Börse geprüft werden.
- Ein echter Live-Lauf gegen Binance/OKX mit echten Schlüsseln und der Windows-Start
  auf dem Ziel-PC sind noch nicht geprüft (das kann nur vie v mit seinen Zugängen).
- Die lokale KI braucht LM Studio auf demselben PC; ohne laufenden Server handelt die App nicht (HOLD).
- Updates: Die GitHub-Release der Update-Funktion ist noch nicht veröffentlicht; der komplette
  Ablauf ist nur mit einem lokalen Fake-Update-Server getestet (keine echten GitHub-Aufrufe in
  den Tests, kein Token nötig). Der Windows-Start über `run_windows.bat`/`launcher.py` mit
  echten `app-versions`-Ordnern und der Rückfall auf dem Ziel-PC sind noch nicht geprüft (das
  geht nur auf Windows). Die optionale `.sig`-Datei ist eine zusätzliche Prüfsumme der
  Update-Beschreibung, keine kryptografische Signatur mit privatem Schlüssel.
