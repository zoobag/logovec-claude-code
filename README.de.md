# Logovec für Claude Code

[English](README.md)

Logos und Rastergrafiken mit [Logovec](https://logovec.com) direkt aus Claude Code vektorisieren:
druckfertige SVG-, PDF- und AI-Dateien mit Pantone-Sonderfarben, Breite in Millimetern und
kostenlosen Farbänderungen. Dieses Repository ist Plugin und Marketplace für Claude Code zugleich.

Sag Claude zum Beispiel:

- „Vektorisiere `logo.png` als PDF und SVG, 80 mm breit.“
- „Welche Pantone-Farben hat `badge.jpg`?“
- „Mach `c2` zu PANTONE 186 C und exportiere das Logo als AI.“

Claude erstellt zuerst eine kostenlose Vorschau und zeigt dir die Palette; Vektordateien kosten
einen Credit, und Claude fragt dich, bevor es ihn ausgibt.

## Voraussetzungen

- Claude Code (Terminal, Desktop-App oder IDE) mit Internetzugang zu `logovec.com`.
- `python3` ab Version 3.9. Die meisten Linux-Systeme haben es. Auf macOS kommt es mit den
  Xcode Command Line Tools (`xcode-select --install`; ohne sie öffnet `python3` nur ein
  Installationsfenster) oder von [python.org](https://www.python.org/downloads/). Unter Windows
  (noch ungetestet) Python installieren und prüfen, dass `python3` in der Shell von Claude Code
  läuft.
- Ein Logovec-Konto. Claude verbindet es im Browser; kein Schlüssel zum Kopieren.

## Installation

In einer Sitzung von Claude Code:

```text
/plugin marketplace add zoobag/logovec-claude-code
/plugin install logovec@logovec
```

Oder in der Shell:

```bash
claude plugin marketplace add zoobag/logovec-claude-code
claude plugin install logovec@logovec
```

Danach `/reload-plugins` oder eine neue Sitzung. Der Skill heißt `/logovec:vectorize`; Claude
nutzt ihn auch von selbst, wenn du nach einer Vektorisierung fragst.

Updates: `claude plugin update logovec@logovec` oder `/plugin` → Installed → Update now. Das
Plugin hat eine feste Versionsnummer, ein Update kommt also mit einer neuen Version. Automatische
Updates sind bei Marketplaces von Drittanbietern zunächst aus; einschalten unter `/plugin` →
Marketplaces.

## Konto verbinden

Sag Claude „Verbinde Logovec“ oder fang gleich mit einer Vektorisierung an. Claude startet die
Anmeldung:

1. Dein Browser öffnet die Seite von Logovec für die Anmeldung, und Claude zeigt dir den Link
   und einen Code (der Link geht auch auf einem anderen Gerät). Melde dich dort an, falls
   nötig; mit dem Link per E-Mail gibst du danach den Code aus dem Chat auf der Seite ein.
2. Prüfe, dass die Seite denselben Code zeigt wie Claude im Chat, etwa `BCDF-GHJK`, und
   bestätige. Bestätige nur eine Anmeldung, die du selbst gestartet hast. Den Namen der
   Anwendung auf der Seite wählt das Programm selbst, geprüft ist er nicht.
3. Claude wartet auf die Bestätigung und speichert einen neuen API-Schlüssel in
   `~/.config/logovec/credentials.json` (mit `XDG_CONFIG_HOME` als absolutem Pfad in
   `$XDG_CONFIG_HOME/logovec/`, unter Windows `%APPDATA%\logovec\credentials.json`), lesbar
   nur für dich. Der Schlüssel erscheint nie im Chat. Claude nennt dir das Konto, das den Code
   bestätigt hat (`a…@example.com`); bist du das nicht, melde dich gleich wieder ab. Über jeden
   so angelegten Schlüssel schickt dir Logovec außerdem eine E-Mail.

Der Schlüssel heißt „Claude Code“ unter [Konto → API-Schlüssel](https://logovec.com/de/account/api)
und lässt sich dort jederzeit widerrufen. Standardmäßig legt die Anmeldung einen
**Live-Schlüssel** für eigene Bilder an, der Credits verbraucht. Zum kostenlosen Ausprobieren
nach einem **Test-Schlüssel** fragen („Verbinde Logovec mit einem Test-Schlüssel“): Vektordateien
gibt es dann nur für die Beispielbilder, eigene Bilder liefern Vorschau und Palette.

Zum Trennen Claude bitten, sich bei Logovec abzumelden: `logout` widerruft den Schlüssel und
löscht die Datei. Claude soll dich vorher fragen; ob Claude Code selbst nachfragt, hängt vom
Berechtigungsmodus ab (im Auto-Modus oder mit weiten Allow-Regeln nicht). Eine neue Anmeldung
widerruft den Schlüssel, den eine frühere gespeichert hat; einen Schlüssel, den du selbst in die
Datei geschrieben hast, lässt sie gültig.

Die Anmeldung geht auch im Terminal ohne Claude:

```bash
python3 skills/vectorize/scripts/logovec.py login          # zeigt Link und Code, öffnet den Browser
python3 skills/vectorize/scripts/logovec.py login --wait   # wartet bis 10 s, danach 90 s; wiederholen, bis fertig
```

### Alternative: API-Schlüssel in `LOGOVEC_KEY` (Server, CI)

Wo kein Browser zur Hand ist, den Schlüssel selbst setzen:

1. Auf [logovec.com](https://logovec.com) anmelden und
   [Konto → API-Schlüssel](https://logovec.com/de/account/api) öffnen.
2. Einen Schlüssel anlegen:
   - **Test-Schlüssel** (`lv_test_…`): kostenlos, zum Ausprobieren. Vektordateien gibt es nur
     für die Beispielbilder; eigene Bilder liefern Vorschau und Palette.
   - **Live-Schlüssel** (`lv_live_…`): für eigene Bilder, verbraucht Credits.
3. Den Schlüssel als Umgebungsvariable `LOGOVEC_KEY` setzen, auf eine von zwei Arten:
   - Im Shell-Profil (`~/.zshrc` oder `~/.bashrc`):

     ```bash
     export LOGOVEC_KEY="lv_live_..."
     ```

   - Oder in den Benutzereinstellungen `~/.claude/settings.json`:

     ```json
     {
       "env": { "LOGOVEC_KEY": "lv_live_..." }
     }
     ```

     Nur in den Benutzereinstellungen, nie in der `.claude/settings.json` eines Projekts, die
     mit ins Repository kommt.
4. Claude Code neu starten und „Logovec-Status“ fragen.

`LOGOVEC_KEY` geht der Zugangsdatei vor. Kopiere einen Schlüssel nie in den Chat; Claude fragt
nicht danach und liest die Zugangsdatei nicht.

Optional: `LOGOVEC_API_URL` ändert die Adresse der API (Standard `https://logovec.com/v1`); sie
darf nur auf `logovec.com` oder `localhost` zeigen, denn Umgebungsvariablen
kann auch ein Projekt setzen, und es soll deinen Schlüssel nicht umleiten können. Die
Zugangsdatei hat die Felder `api_key` und, wenn nicht der Standard, `base_url` (jede
https-Adresse, weil Schlüssel und Adresse aus derselben Datei kommen); du kannst sie auch selbst
schreiben, sie gehört aber nur dir (`chmod 600`): Eine Zugangsdatei, die andere Nutzer lesen
können oder die jemand anderem gehört, nimmt das Skript nicht (`credentials_insecure`), ebenso
wenig ein relatives `XDG_CONFIG_HOME`, damit kein Projekt eine eigene Datei unterschieben kann.
`LOGOVEC_NO_BROWSER=1` hält die Anmeldung davon ab, einen Browser zu öffnen.

## Sandbox

Wer die Sandbox von Claude Code nutzt, gibt in `~/.claude/settings.json` `logovec.com` frei und
für die Anmeldung das Schreiben in `~/.config/logovec`:

```json
{
  "sandbox": {
    "network": { "allowedDomains": ["logovec.com"] },
    "filesystem": { "allowWrite": ["~/.config/logovec"] }
  }
}
```

Statt des zweiten Eintrags kannst du die Anmeldung einmal im Terminal ausführen (siehe oben).
`logovec.com` ist der einzige Host, den das Plugin braucht, für Anmeldung, API und Downloads.
Dateien landen in einem Ordner `<Name>-logovec/` neben dem Bild oder dort, wohin
`--out` zeigt. Die Sandbox lässt Claude im Arbeitsordner schreiben; andere Orte dort freigeben
oder `--out` nutzen.

## Kosten

- **Test-Schlüssel** kosten nie etwas.
- **Vorschauen und Farbschätzungen** sind bis 200 am Tag frei, gemeinsam für alle
  Live-Schlüssel des Kontos. Darüber zahlt ein Live-Schlüssel 1 Credit je angefangene 10 Aufrufe;
  das Skript hält dann an, und Claude fragt vorher.
- **Volles Ergebnis** (`vectorize` oder `unlock`): 1 Credit je Bild, mit allen Formaten,
  Farbänderungen und Downloads für 30 Tage. Dasselbe Bild kostet nichts mehr, solange sein
  Ergebnis gilt. Gescheiterte Jobs kosten nichts.
- **Änderungen** an Farben, Formaten oder Breite (`export`) sind kostenlos.
- Claude fragt vor jedem Credit. Der Skill erlaubt nur die kostenlosen Befehle vorab, und nur in
  dem Turn, in dem er aufgerufen wird; je nach Berechtigungsmodus fragt deshalb auch Claude Code
  vor `vectorize`, `unlock`, `paid-preview` und `paid-estimate`. Im Auto-Modus, mit einer weiten
  Regel wie `Bash(python3 *)` oder ohne Berechtigungsprüfung fragt es nicht; dann schützt nur
  Claudes eigene Frage deine Credits. In späteren Turns kann Claude Code auch vor den kostenlosen
  Befehlen fragen.
- Ein abgebrochener oder zu lange laufender Befehl kostet nie doppelt: Derselbe Befehl findet
  binnen 24 Stunden denselben Job wieder.
- Credits gibt es nur für Unternehmen, mit Nettopreisen:
  [logovec.com/de/credits](https://logovec.com/de/credits).

## Datenschutz

- Das Skript `logovec.py` schickt dein Bild direkt von deinem Rechner an Logovec, dessen Server
  in der EU stehen. Es geht nicht über Claude oder Anthropic; Claude sieht nur die Textausgabe
  des Skripts (Palette, Dateipfade, Status des Jobs).
- Claude öffnet deine Bilder nicht von sich aus. Bittest du Claude, ein Ergebnis anzusehen, geht
  das Bild als Teil des Gesprächs an Anthropic.
- Bei einer Bild-Adresse lädt Logovec das Bild von dort.
- Logovec bewahrt Vorschauen und Ergebnisse von Test-Schlüsseln 24 Stunden auf, Ergebnisse von
  Live-Schlüsseln 30 Tage; bitte Claude, einen Job zu löschen, dann ist er sofort weg. Mehr in der
  [Datenschutzerklärung](https://logovec.com/de/privacy).
- Der Schlüssel geht nur als `Authorization`-Header an `logovec.com`, nie an Download-Links, und
  wird nie ausgegeben. Die Anmeldung schickt keinen Schlüssel, nur den Namen des Schlüssels
  („Claude Code“ oder dein `--name`) und den Modus. Außer Bild samt Dateinamen (ohne Ordner)
  und Einstellungen schickt das Skript nur den User-Agent `logovec-claude-plugin/<Version>` und
  deine Sprache (Deutsch oder Englisch).

## Wo es läuft

Nur in Claude Code mit Internetzugang. In claude.ai und in Skills über die Claude-API geht es
nicht: Sie laufen in einer Umgebung, die `logovec.com` nicht erreicht.

## Den Skill ohne Plugin nutzen

Den Ordner `skills/vectorize` nach `~/.claude/skills/vectorize` (für alle Projekte) oder nach
`.claude/skills/vectorize` in einem Projekt kopieren:

```bash
git clone https://github.com/zoobag/logovec-claude-code.git logovec-claude
cp -R logovec-claude/skills/vectorize ~/.claude/skills/vectorize
```

Der Skill heißt dann `/vectorize`. Updates gehen von Hand: den Ordner erneut kopieren.

## Das Skript allein

`skills/vectorize/scripts/logovec.py` läuft auch im Terminal. Jeder Befehl gibt ein JSON-Objekt
aus; Exit-Code 0 bei Erfolg, 1 bei einem Fehler von API, Netz oder Job, 2 bei einem Bedienfehler.

| Befehl | Zweck |
| --- | --- |
| `status` | Modus, Credits, freie Vorschauen |
| `login [--test] [--name NAME] [--no-browser]` | Anmeldung im Browser starten; zeigt Link und Code |
| `login --wait` | Bis 90 s auf die Bestätigung warten und den Schlüssel speichern |
| `logout` | Gespeicherten Schlüssel widerrufen und Zugangsdatei löschen |
| `samples [--download all]` | Beispielbilder für Test-Schlüssel |
| `estimate <Bild>` | Palette mit Pantone-Vorschlägen (kostenlos, bucht nie) |
| `preview <Bild> [Optionen]` | Vorschau-PNG und Palette (kostenlos, bucht nie) |
| `paid-preview`, `paid-estimate` … `--yes` | Dasselbe über den 200 freien am Tag (Credits mit Live-Schlüssel) |
| `vectorize <Bild> [Optionen] --yes` | Volles Ergebnis (1 Credit mit Live-Schlüssel) |
| `unlock <Job> --yes` | Vorschau freischalten (1 Credit mit Live-Schlüssel) |
| `export <Job> [Änderungen]` | Farben, Namen, Formate oder Breite ändern (kostenlos) |
| `job <Job> [--wait] [--download]` | Status und Dateien eines Jobs |
| `pantone <Suche>` | Pantone-Namen suchen |
| `delete <Job>` | Job und Dateien bei Logovec löschen |

`python3 skills/vectorize/scripts/logovec.py <Befehl> --help` nennt alle Optionen.
Pantone-Namen und -Vorschläge sind unverbindlich; vor dem Druck mit einem Farbfächer oder Proof
prüfen. PANTONE® ist eine eingetragene Marke der Pantone LLC.

## Entwicklung

```bash
claude --plugin-dir .                                         # Plugin für eine Sitzung laden
claude plugin validate . --strict                             # Plugin und Skill prüfen
claude plugin validate .claude-plugin/marketplace.json --strict
python3 -m pytest tests                                       # Tests gegen eine nachgebaute API
uvx ruff check . && uvx ruff format --check .                 # Lint und Format
uvx --with pytest mypy --strict skills tests                  # Typen
```

Die Tests brauchen nur pytest und laufen unter Linux und macOS;
`LOGOVEC_TEST_PYTHON=/usr/bin/python3` lässt die Befehle mit einem anderen Python laufen. Sie
öffnen nie einen Browser und schreiben die Zugangsdatei nur unter ein vorübergehendes
`XDG_CONFIG_HOME`. Für einen Testserver auf dem
eigenen Rechner `LOGOVEC_API_URL=http://localhost:<port>/v1` setzen und für die Anmeldung dazu
`XDG_CONFIG_HOME` auf einen Testordner, damit deine echte Anmeldung unberührt bleibt.

Das Plugin entsteht im Hauptrepository von Logovec und wird zu jeder Version hierher kopiert;
Änderungen nur hier würden dabei überschrieben. Fehler und Wünsche bitte als GitHub-Issue oder an
info@logovec.com.

## Lizenz

MIT, siehe [LICENSE](LICENSE). Die Lizenz gilt für dieses Plugin, nicht für den Dienst Logovec:
Für die Nutzung der API gelten die [AGB](https://logovec.com/de/terms).
