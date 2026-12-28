# OpenSODA Wyoming STT

This add-on exposes [opensoda](https://github.com/AuroraWright/opensoda) as a
Wyoming speech-to-text service for Home Assistant Assist. It builds the
recognizer from source when the add-on is installed.

## Install

1. In Home Assistant, open **Settings → Apps → App store → ⋮ → Repositories**.
2. Add `https://github.com/AuroraWright/opensoda` and refresh the store.
3. Install **OpenSODA (Wyoming STT)** from the repository.
4. Copy a compatible Chrome SODA language pack into `/share/soda_models/<language>/<version>/SODAModels`.
5. In the add-on options, set `language` and `pack_path` to match that pack, then start the add-on.
6. Add the **Wyoming Protocol** integration using host `core-opensoda-wyoming` and port `10300`, then select it as Assist's speech-to-text engine.

The add-on does not include or download language packs. They must be supplied
locally and remain subject to Google's terms. Home Assistant OS or Supervised
is required to install add-ons.
