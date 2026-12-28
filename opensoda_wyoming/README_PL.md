# OpenSODA Wyoming STT

[![Dodaj repozytorium dodatków do Mojego Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fgrzestel%2Fopensoda)

Ten dodatek udostępnia [opensoda](https://github.com/AuroraWright/opensoda)
jako usługę rozpoznawania mowy (STT) przez protokół Wyoming dla Home Assistant
Assist. Podczas instalacji dodatek kompiluje rozpoznawarkę ze źródeł.

## Instalacja

1. W Home Assistant otwórz **Ustawienia → Aplikacje → Sklep z aplikacjami → ⋮ → Repozytoria**.
2. Dodaj adres `https://github.com/grzestel/opensoda` i odśwież sklep.
3. Zainstaluj z repozytorium **OpenSODA (Wyoming STT)**.
4. Uruchom dodatek i otwórz panel **OpenSODA** w Home Assistant. Jeśli model
   nie został jeszcze zaimportowany, działa tylko panel importu; usługa
   Wyoming uruchomi się automatycznie po pomyślnym imporcie.
5. Kliknij wybór folderu i wskaż folder jednej wersji polskiego pakietu Chrome,
   na przykład `1.3071.0`, w którym znajduje się `SODAModels`. Możesz też
   wybrać bezpośrednio folder `SODAModels` i wpisać jego numer wersji w panelu.
6. Kliknij **Importuj folder**. Dodatek sprawdzi konfigurację rozpoznawania
   i spróbuje załadować pakiet przez `soda_transcribe` przed zapisaniem go.
   Nieprawidłowe pliki zostaną odrzucone; po poprawnej weryfikacji pojawi się
   okno potwierdzenia.
7. Dodaj integrację **Wyoming Protocol**, używając hosta
   `core-opensoda-wyoming` i portu `10300`. W Assist ustaw język polski
   i wybierz usługę STT `OpenSODA`. Jeśli integracja była już skonfigurowana,
   przeładuj ją po imporcie modelu, aby odświeżyć obsługiwane języki.

## Aktualizacje

Opublikowanie stabilnego wydania GitHub z tagiem `vMAJOR.MINOR.PATCH`
automatycznie aktualizuje wersję dodatku w repozytorium. Home Assistant wykryje
aktualizację po odświeżeniu repozytorium dodatków. Aby instalować aktualizacje
automatycznie, włącz automatyczne aktualizacje dodatku w Home Assistant.

## Gdzie znaleźć folder modelu Chrome

**Windows:** naciśnij `Win+R` i wpisz
`%LOCALAPPDATA%\Google\Chrome\User Data\SODALanguagePacks\pl-PL`. Otwórz folder
konkretnej wersji, na przykład `1.3071.0`; w środku powinien znajdować się
folder `SODAModels`. W panelu dodatku wybierz folder wersji.

**macOS:** `~/Library/Application Support/Google/Chrome/SODALanguagePacks/pl-PL`

**Linux:** `~/.config/google-chrome/SODALanguagePacks/pl-PL`

Jeśli folder `pl-PL` nie istnieje, Chrome nie pobrał jeszcze polskiego pakietu
modelu.

## Ważne informacje

Panel importu działa przez Home Assistant Ingress i nie otwiera dodatkowego
publicznego portu. Pliki są wysyłane fragmentami po 8 MiB, aby zmieścić się
w limitach żądań Ingress; import folderu jest ograniczony do 2 GiB. Okno
importu pokazuje postęp wysyłania i instalacji oraz bieżący log; szczegółowy
log serwera jest dostępny w logach dodatku. Dodatek obsługuje wyłącznie język
polski; nie zawiera pakietów modeli ani nie pobiera ich automatycznie. Model
należy dostarczyć lokalnie i używać zgodnie z warunkami Google. Do instalacji
dodatków wymagany jest Home Assistant OS lub Home Assistant Supervised.
