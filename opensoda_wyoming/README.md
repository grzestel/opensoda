# OpenSODA Wyoming STT

**Dodatek obsługuje tylko język polski. / This add-on supports Polish only.**

[![Add app repository to My Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fgrzestel%2Fopensoda)

Polski: [Instrukcja dodatku po polsku](README_PL.md).

This add-on exposes [opensoda](https://github.com/AuroraWright/opensoda) as a
Wyoming speech-to-text service for Home Assistant Assist. It uses prebuilt
container images for `amd64` and `aarch64`, so Home Assistant downloads the
image instead of compiling the recognizer on the device.

## Install

1. In Home Assistant, open **Settings → Apps → App store → ⋮ → Repositories**.
2. Add `https://github.com/grzestel/opensoda` and refresh the store.
3. Install **OpenSODA (Wyoming STT)** from the repository.
4. Start the add-on and open the **OpenSODA** panel in Home Assistant. Without
   an imported model, only the import panel runs; the Wyoming service starts
   automatically after a successful import.
5. Click the folder picker and select Chrome's `pl-PL` folder. The add-on
   automatically selects the highest numeric version containing
   `SODAModels` and skips the other versions.
6. Click **Importuj folder**. The add-on checks the expected recognizer
   configuration and loads the pack with `soda_transcribe` before installing it.
   Invalid files are rejected; a confirmation dialog appears after successful
   validation.
7. Home Assistant discovers the **Wyoming Protocol** service. Confirm the
   discovered integration, then select **OpenSODA** as the STT service and
   Polish as the language in your Assist pipeline. If the integration was
   already configured, reload it after importing the model.

## Znalezienie folderu modelu w Chrome

**Windows:** naciśnij `Win+R` i wpisz
`%LOCALAPPDATA%\Google\Chrome\User Data\SODALanguagePacks\pl-PL`. W panelu
OpenSODA wybierz właśnie folder `pl-PL`, nie znajdujący się w nim folder
`SODAModels`. Dodatek zaimportuje najwyższą wersję numeryczną.

Na macOS folder znajduje się pod
`~/Library/Application Support/Google/Chrome/SODALanguagePacks/pl-PL`, a na
Linuxie zwykle pod `~/.config/google-chrome/SODALanguagePacks/pl-PL`.
Jeśli folder `pl-PL` nie istnieje, Chrome nie ma pobranego polskiego modelu.

The upload panel is available through Home Assistant ingress; it does not open
an additional public port. Files are sent sequentially in 8 MiB chunks to fit
ingress request limits; a folder upload is limited to 2 GiB. The import dialog
shows upload, validation, and activation progress with server logs. The add-on
is configured for Polish only and does not include or download language packs;
the pack must be supplied locally and remains subject to Google's terms.
Home Assistant OS or Supervised is required to install add-ons.
