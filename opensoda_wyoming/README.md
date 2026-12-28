# OpenSODA Wyoming STT

This add-on exposes [opensoda](https://github.com/AuroraWright/opensoda) as a
Wyoming speech-to-text service for Home Assistant Assist. It builds the
recognizer from source when the add-on is installed.

## Install

1. In Home Assistant, open **Settings → Apps → App store → ⋮ → Repositories**.
2. Add `https://github.com/grzestel/opensoda` and refresh the store.
3. Install **OpenSODA (Wyoming STT)** from the repository.
4. Start the add-on and open the **OpenSODA** panel in Home Assistant.
5. Click the folder picker and select the Chrome folder for one Polish version
   (for example `1.3071.0`, which contains `SODAModels`). You can also select
   `SODAModels` directly and enter its numeric version in the panel.
6. Click **Importuj folder**. The add-on copies the files into
   `/share/soda_models/pl-PL/<version>/SODAModels` and detects the newest
   numeric version automatically.
7. Add the **Wyoming Protocol** integration using host `core-opensoda-wyoming`
   and port `10300`, then select it as Assist's speech-to-text engine.

The upload panel is available through Home Assistant ingress; it does not open
an additional public port. Folder uploads are limited to 2 GiB. The add-on is
configured for Polish only and does not include or download language packs;
the pack must be supplied locally and remains subject to Google's terms.
Home Assistant OS or Supervised is required to install add-ons.
