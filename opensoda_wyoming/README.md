# OpenSODA Wyoming STT

[![Add app repository to My Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fgrzestel%2Fopensoda)

Polski: [Instrukcja dodatku po polsku](README_PL.md).

This add-on exposes [opensoda](https://github.com/AuroraWright/opensoda) as a
Wyoming speech-to-text service for Home Assistant Assist. It builds the
recognizer from source when the add-on is installed.

## Install

1. In Home Assistant, open **Settings → Apps → App store → ⋮ → Repositories**.
2. Add `https://github.com/grzestel/opensoda` and refresh the store.
3. Install **OpenSODA (Wyoming STT)** from the repository.
4. Start the add-on and open the **OpenSODA** panel in Home Assistant. Without
   an imported model, only the import panel runs; the Wyoming service starts
   automatically after a successful import.
5. Click the folder picker and select the Chrome folder for one Polish version
   (for example `1.3071.0`, which contains `SODAModels`). You can also select
   `SODAModels` directly and enter its numeric version in the panel.
6. Click **Importuj folder**. The add-on checks the expected recognizer
   configuration and loads the pack with `soda_transcribe` before installing it.
   Invalid files are rejected; a confirmation dialog appears after successful
   validation.
7. Add the **Wyoming Protocol** integration using host `core-opensoda-wyoming`
   and port `10300`. In Assist, set the language to Polish and select the
   `OpenSODA` STT service. If the integration was already configured, reload it
   after importing the model to refresh its supported languages.

## Updates

Publishing a stable GitHub Release tagged `vMAJOR.MINOR.PATCH` automatically
updates the add-on version in this repository. Home Assistant can then discover
the update when it refreshes the add-on repository. To install updates
automatically, enable automatic updates for the add-on in Home Assistant.

## Znalezienie folderu modelu w Chrome

**Windows:** naciśnij `Win+R` i wpisz
`%LOCALAPPDATA%\Google\Chrome\User Data\SODALanguagePacks\pl-PL`. Otwórz
pojedynczy folder wersji, np. `1.3071.0`; w środku znajduje się `SODAModels`.
W panelu OpenSODA wybierz właśnie folder wersji.

Na macOS folder znajduje się pod
`~/Library/Application Support/Google/Chrome/SODALanguagePacks/pl-PL`, a na
Linuxie zwykle pod `~/.config/google-chrome/SODALanguagePacks/pl-PL`.
Jeśli folder `pl-PL` nie istnieje, Chrome nie ma pobranego polskiego modelu.

The upload panel is available through Home Assistant ingress; it does not open
an additional public port. Files are uploaded in 8 MiB chunks to fit ingress
request limits, and folder uploads are limited to 2 GiB. The add-on is
configured for Polish only and does not include or download language packs;
the pack must be supplied locally and remains subject to Google's terms.
The import dialog shows transfer and installation progress and a live log;
server-side details are also available in the add-on logs. Home Assistant OS
or Supervised is required to install add-ons.
