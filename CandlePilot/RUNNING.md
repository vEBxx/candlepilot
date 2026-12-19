# CandlePilot – Start unter Windows

## 1. Voraussetzungen
- Windows 10/11, Internetzugang
- Python 3.11 oder 3.12 von https://www.python.org/downloads/windows/
  (beim Installieren „Add python.exe to PATH“ anhaken)

## 2. Start
1. ZIP entpacken, z. B. nach `C:\CandlePilot`.
2. Im Ordner `CandlePilot` die Datei `run_windows.bat` doppelklicken.
   - Eine vorhandene `.venv` im Ordner wird sofort erkannt und genutzt.
   - Sonst sucht das Skript Python in dieser Reihenfolge: `py -3`, `python`, `python3`.
   - Beim ersten Start wird `.venv` angelegt und PySide6 sowie pyqtgraph werden installiert.
   - Danach startet die App über `launcher.py`. Fehlt Python komplett, zeigt das Skript eine klare Meldung.

Alternativ per Eingabeaufforderung:
```bat
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe main.py
```

## 3. Tests (ohne Oberfläche, ohne echtes Netz)
```bat
.venv\Scripts\python.exe -m pip install pytest
.venv\Scripts\python.exe -m pytest -q
```
Erwartet: 449 Tests grün (auf Linux und Windows).

## 4. Hinweise
- Die App startet im Testmodus (Spielgeld). Echte Börsen- und KI-Aufrufe sind in Tests deaktiviert.
- KI über LM Studio: lokal auf demselben PC, Server auf http://127.0.0.1:1234/v1.
- Schlüssel werden unter Windows mit DPAPI verschlüsselt gespeichert.
