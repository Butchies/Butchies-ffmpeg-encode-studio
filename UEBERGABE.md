# Übergabe-Prompt – ffmpeg_encode Studio (Stand 30.11.2026)

Windows-Programm: Song + Bild → YouTube-Video. Aufbau und Regeln: `CLAUDE.md`. Nutzer: Deutsch, technisch unerfahren, einfach erklären; bei Releases Fortschritt in Prozent angeben.

## Was gemacht wurde
- Bis 1.11.0: Übergänge, Visualizer, Markieren (KI), Bild-Effekte, Shorts-Auswahl, Selbst-Lernen, KI-Video (Wan2.2), Hardware-Analyse, Tuner, Arbeitsspeicher-Prüfung.
- **1.6.3:** Fensterknöpfe (`.winctl`) sitzen in der Kopfzeile statt darüber zu schweben.
- **Ladezeiten (Nutzerwunsch 30.11.): Bilder wurden mehrfach in voller Größe verarbeitet.** Gefunden und im Arbeitsordner geändert (**noch nicht committet**, `ffmpeg_encode_studio.py` + `ui/app.js`):
  - Beim Laden entsteht einmal eine Arbeitskopie max. 2048 px (`WORK_PX`, `work_src()`); Analyse, KI-Standbild, Übergangs-/Visualizer-Vorschau nutzen sie statt des Originals.
  - `/api/still` (Vorschau) wird zwischengespeichert (`preview-<token>-<fmt>-<fit>.jpg`) und nur neu gerendert, wenn sich Bild/Format/Einpassung ändern; `refreshStill` im UI überspringt gleiche Anfragen, kein `?t=`-Zufallswert mehr.
  - `/api/unstage` räumt Arbeitskopie, Vorschaubild und Cache auf.
  - Getestet nur mit synthetischem 6000×4000-Bild (Laden 0,33 s, Vorschau wiederholt 0,0 s); **nicht auf echtem Windows/WebView2 gemessen**, KI-Start (`/api/ai/start`) nicht gemessen.

## Was offen ist
1. `VERSION` auf **1.11.1** erhöhen, Eintrag in `RELEASE.md` und Notiz in `CLAUDE.md`, committen (als „Claude“, vorher `git fetch`), auf `main` pushen, Workflow `encoder-exe.yml` abwarten, Release `encoder-v1.11.1` prüfen.
2. Weitere Doppelarbeit prüfen: `kiSend`/`aiInfo`/`refreshCommand` feuern bei jedem `changed()`; `ai_still` pro KI-Start.
3. Nutzer die Ladezeiten auf seinem PC testen lassen und Rückmeldung abwarten.
