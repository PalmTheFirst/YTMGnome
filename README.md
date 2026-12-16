# YTMGnome

Een native **GNOME (GTK4 + Libadwaita)** YouTube Music desktop-applicatie met gesynchroniseerde songteksten, ingebouwde videoclip-ondersteuning, blur- & gradiënteffecten, een leerzame linker Mini-Player en volledige ondersteuning voor **profielen & Brand Accounts**.

## Waarom Python (en niet Rust)?

- **YouTube Music ecosysteem**: Python biedt [`ytmusicapi`](https://ytmusicapi.readthedocs.io/) (inclusief volledige Brand Account / `X-Goog-PageId` ondersteuning, Home mood chips, Quick Picks, timed lyrics en bibliotheekbeheer) én [`yt-dlp`](https://github.com/yt-dlp/yt-dlp) voor betrouwbare audio- en videostreams. Rust-alternatieven lopen achter op YouTube's frequente API-wijzigingen en roepen voor streams alsnog `yt-dlp` aan.
- **Native GNOME snelheid**: Via PyGObject draaien alle zware onderdelen (GTK4 GPU-rendering, Libadwaita, GStreamer `uridecodebin` + `gtk4paintablesink` videodecodering) volledig in gecompileerde C/Rust-bibliotheken — zonder zware embedded browser of WebKit-webpagina's.

## Functies

- **Authentieke YouTube Music Home**: Mood-filterchips (*Ontspannen, Feelgood, Oppeppen, Trainen, Focus, Feest, Woon-werkverkeer, …*), het 4-rijen **Snelle keuzes (Quick Picks)** raster en persoonlijke ontdekkingsrijen.
- **Linker Mini-Player met Muziekkennis**:
  - Afspelen/pauzeren, zoeken, shuffle, repeat, volume, liken en directe Audio ↔ Video schakelaar.
  - **Info & Leer**: Automatische achtergrondinfo over het **nummer**, biografie & weetjes over de **artiest** (YouTube Music + Wikipedia NL/EN), **vergelijkbare artiesten** en **album-info met mini-tracklist**.
  - Compacte **gesynchroniseerde Lyrics** en **Wachtrij** direct in de zijbalk.
- **Gesynchroniseerde Lyrics & Bioscoop Video (Stage)**:
  - Multi-source synced lyrics (LRCLIB + YouTube Music timed lyrics). Klik op een regel om direct naar dat moment te springen.
  - GPU-versnelde video via GStreamer `gtk4paintablesink` met behoud van je afspeeltijd bij wisselen tussen Audio en Video.
- **GNOME Stijl met Blur & Gradiënten**:
  - Dynamische kleur-extractie uit de huidige albumhoes past accentkleuren en achtergrondgradiënten live aan.
  - Zachte Gaussian-blurred albumhoezen als achtergrond over het hele venster, detailpagina's en Lyrics/Video Stage.
- **Apart Native GNOME Inlogscherm & Brand Accounts**:
  - Eigen los **native GTK4/Libadwaita inlogscherm** (geen ingebouwde webpagina) bij het opstarten of via het profielmenu.
  - **1-klik browserkoppeling** (leest veilig je bestaande sessie uit Chrome, Firefox, Chromium, Brave, Edge, Vivaldi, LibreWolf of Zen), **Google Apparaatcode (OAuth)** via je eigen browser, én slimme import voor `cookies.txt`, `browser.json`, `cURL`, `fetch()` en Request Headers.
  - Live verificatie en directe selectie van al je gekoppelde **YouTube-profielen & Brand Accounts** (`X-Goog-PageId` / `onBehalfOfUser`).
  - Stel je gewenste Brand Account in als **★ Standaard profiel**, zodat YTMGnome direct met het juiste profiel opstart.
- **MPRIS2 GNOME Integratie**: Mediabediening in de GNOME-bovenbalk, vergrendelscherm en mediatoetsen via native `Gio.DBus`.

## Flatpak bouwen & gebruiken

### Bouwen & installeren

```bash
bash build_flatpak.sh
# Of inclusief deelbare YTMGnome.flatpak bundel:
bash build_flatpak.sh --bundle
```

### Starten

```bash
flatpak run nl.ytmgnome.App
```

Installeren van de bundel op een andere Linux-pc:

```bash
flatpak install --user YTMGnome.flatpak
```

## Lokaal starten (zonder Flatpak)

```bash
bash run.sh
```

## Sneltoetsen

| Sneltoets | Actie |
|---|---|
| `Spatie` | Afspelen / Pauzeren |
| `Ctrl+F` | Zoeken |
| `Ctrl+L` | Open grote Lyrics & Video Stage |
| `Ctrl+V` | Schakel Audio ↔ Videoclip |
| `Ctrl+← / →` | Vorige / Volgende nummer |
