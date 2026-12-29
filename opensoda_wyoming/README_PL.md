# OpenSODA Wyoming STT

**Dodatek obsługuje tylko język polski.**

[![Dodaj repozytorium dodatków do Mojego Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fgrzestel%2Fopensoda)

Ten dodatek udostępnia [opensoda](https://github.com/AuroraWright/opensoda)
jako usługę rozpoznawania mowy (STT) przez protokół Wyoming dla Home Assistant
Assist. Korzysta z gotowych obrazów kontenera dla `amd64` i `aarch64`, dlatego
Home Assistant pobiera obraz zamiast kompilować rozpoznawarkę na urządzeniu.

## Rozmiar dodatku

Dodatek zajmuje około 190 MB plus model językowy. Rzeczywisty pomiar obrazu 0.2.20 (multi-stage Dockerfile) w ghcr.io:

| Architektura | Do pobrania | Po rozpakowaniu |
|---|---|---|
| md64 | 58,5 MB (10 warstw) | ok. 190 MB |
| arch64 | 57,1 MB (10 warstw) | ok. 190 MB |

Model SODA leży osobno w /share/soda_models/pl-PL i nie jest wliczony w te liczby.

Dockerfile jest multi-stage: stage budujący (kompilator, źródła TensorFlow, pliki pośrednie) nie trafia do obrazu runtime — containery only soda_transcribe, potrzebne biblioteki i Python z venv. Wcześniejszy jednoetapowy obraz (0.2.19 i niższe) ważył ok. 1,9 GB, bo zostawiał w sobie całe narzędzia kompilacji i źródła TensorFlow.

## Instalacja

1. W Home Assistant otwórz **Ustawienia → Aplikacje → Sklep z aplikacjami → ⋮ → Repozytoria**.
2. Dodaj adres `https://github.com/grzestel/opensoda` i odśwież sklep.
3. Zainstaluj z repozytorium **OpenSODA (Wyoming STT)**.
4. Uruchom dodatek i otwórz panel **OpenSODA** w Home Assistant. Jeśli model
   nie został jeszcze zaimportowany, działa tylko panel importu; usługa
   Wyoming uruchomi się automatycznie po pomyślnym imporcie.
5. Kliknij wybór folderu i wskaż folder `pl-PL` z pakietami Chrome. Dodatek
   automatycznie wybierze najwyższą wersję numeryczną zawierającą
   `SODAModels` i pominie pozostałe wersje.
6. Kliknij **Importuj folder**. Dodatek sprawdzi konfigurację rozpoznawania
   i spróbuje załadować pakiet przez `soda_transcribe` przed zapisaniem go.
   Nieprawidłowe pliki zostaną odrzucone; po poprawnej weryfikacji pojawi się
   okno potwierdzenia.
7. Home Assistant wykryje usługę **Wyoming Protocol**. Potwierdź znalezioną
   integrację, a następnie w potoku Assist wybierz usługę STT `OpenSODA`
   i język polski. Jeśli integracja była już skonfigurowana, przeładuj ją
   po imporcie modelu.

## Gdzie znaleźć folder modelu Chrome

**Windows:** naciśnij `Win+R` i wpisz
`%LOCALAPPDATA%\Google\Chrome\User Data\SODALanguagePacks\pl-PL`. W panelu
dodatku wybierz folder `pl-PL`, a nie znajdujący się w nim folder
`SODAModels`. Dodatek zaimportuje tylko najwyższą wersję numeryczną.

**macOS:** `~/Library/Application Support/Google/Chrome/SODALanguagePacks/pl-PL`

**Linux:** `~/.config/google-chrome/SODALanguagePacks/pl-PL`

Jeśli folder `pl-PL` nie istnieje, Chrome nie pobrał jeszcze polskiego pakietu
modelu.

## Ważne informacje

Panel importu działa przez Home Assistant Ingress i nie otwiera dodatkowego
publicznego portu. Pliki są wysyłane kolejno we fragmentach 8 MiB, aby mieściły
się w limitach żądań ingress; cały folder może mieć maksymalnie 2 GiB. Okno
importu pokazuje postęp wysyłania, walidacji i aktywacji oraz logi serwera.
Dodatek obsługuje wyłącznie język polski; nie zawiera pakietów modeli ani nie
pobiera ich automatycznie. Model należy dostarczyć lokalnie i używać zgodnie z
warunkami Google. Do instalacji dodatków wymagany jest Home Assistant OS lub
Home Assistant Supervised.
