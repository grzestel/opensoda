# OpenSODA Wyoming STT

This add-on exposes [opensoda](https://github.com/AuroraWright/opensoda) as a
Wyoming speech-to-text service for Home Assistant Assist. It builds the
recognizer from source when the add-on is installed.

## Install

1. In Home Assistant, open **Settings → Apps → App store → ⋮ → Repositories**.
2. Add `https://github.com/grzestel/opensoda` and refresh the store.
3. Install **OpenSODA (Wyoming STT)** from the repository.
4. Copy the Polish Chrome SODA pack into `/share/soda_models/pl-PL/<version>/SODAModels`.
5. Start the add-on. It automatically detects the newest numeric version under `/share/soda_models/pl-PL`.
6. Add the **Wyoming Protocol** integration using host `core-opensoda-wyoming` and port `10300`, then select it as Assist's speech-to-text engine.

The add-on is configured for Polish only. It does not include or download
language packs; the pack must be supplied locally and remains subject to
Google's terms. Home Assistant OS or Supervised is required to install add-ons.
