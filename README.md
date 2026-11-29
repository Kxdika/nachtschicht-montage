# Nachtschicht Montage

Findet deine Kills in Rainbow-Six-Siege-Aufnahmen, schneidet sie zusammen und
setzt jeden Kill bildgenau auf den Beat deines Songs.

## Installieren

1. Rechts unter **Releases** die neueste Version öffnen.
2. **`Nachtschicht-Montage-Setup.exe`** herunterladen und doppelklicken.
3. Fertig – das Programm liegt im Startmenü und auf dem Desktop.

Benötigt Windows 10/11 mit Microsoft Edge WebView2 (bei Windows 11 schon dabei).

## Funktionen

- **Kill-Erkennung** über den Killfeed oben rechts (Texterkennung deines Ingame-Namens)
- **Headshots** werden am ⊕-Symbol erkannt – Filter „nur Headshots“
- **Bibliothek** mit allen Aufnahmen; **Ordner-Überwachung** durchsucht neue Aufnahmen automatisch
- **Beat-Sync**: jeder Schnitt und jeder (erste) Kill eines Clips sitzt auf einem Beat
- **Song-Drop**: der erste Kill landet genau auf dem Drop
- **Clip-Vorschau**, Reihenfolge per Ziehen ändern, Clips entfernen
- Modi: Automatisch (Einzel- und Multikills), jeder Kill einzeln, nur Multikills

## Aufbau

| Ordner/Datei | Inhalt |
|---|---|
| `main.py` | Startpunkt (Programmfenster, `--selftest`) |
| `montage/detect.py` | Kills und Headshots im Killfeed finden |
| `montage/beats.py` | Beats und Drop im Song finden |
| `montage/plan.py` | Clips auf das Beat-Raster legen |
| `montage/render.py` | Schneiden und Zusammenfügen (bildgenau) |
| `montage/library.py` | Bibliothek und Ordner-Überwachung |
| `montage/server.py` | Lokaler Server für die Oberfläche |
| `ui/` | Oberfläche (HTML/CSS/JS) |
| `installer.iss` | Installationsprogramm (Inno Setup) |
| `.github/workflows/` | Baut bei jeder Änderung automatisch die Windows-Version |

## Entwickeln

```
uv run --managed-python --python 3.12 python main.py           # Programmfenster
uv run --managed-python --python 3.12 python main.py --browser # im Browser
```

Einstellungen, Bibliothek und Zwischenspeicher liegen unter `%APPDATA%\Nachtschicht Montage`.

---
Powered by Kadika
