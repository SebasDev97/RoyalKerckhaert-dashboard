# TODO: naar productie

Wat er nog moet gebeuren voordat het dashboard op de echte lijn draait. Volgorde = prioriteit.

**Uitgangspunt:** het draait op de eigen server en in het eigen netwerk van Kerckhaert, en zij beheren het zelf.
Beveiliging tegen het internet weegt daardoor minder zwaar; bescherming tegen vergissingen en een goede
overdracht juist zwaarder.

## 1. Moet vóór ingebruikname

### Eerst uitzoeken (kan de aanpak nog veranderen)
- [ ] Operatordashboard testen op de Exor eX710 (1 GB RAM), met de nieuwe Grafana-versie: werkt het in de browser van het paneel? Daarna een hele dienst laten draaien: geheugengebruik en verversingsinterval. Werkt het niet, dan is voor de operator een andere oplossing nodig.
- [ ] Operatordashboard passend maken voor 1280×800: het is nu 33 pixels te hoog, en in de kalibratiecheck vallen de vijfde parameter en de kolom *Status* (OK/AANPASSEN) buiten beeld.
- [ ] Afspraak met de PLC-programmeur plannen. De `TODO_`-signalen en de echte NodeIds hangen daarvan af en duren waarschijnlijk het langst.
- [ ] De vragen aan de IT-afdeling (hieronder) uitzetten.

### Vragen aan de IT-afdeling van Kerckhaert
- [ ] Kan er een **Linux-VM** komen? Voorkeur boven Windows Server: het zijn Linux-containers, dus Windows vraagt een extra virtualisatielaag. Met Docker Engine, niet Docker Desktop (dat start pas na inloggen en vraagt een licentie boven 250 medewerkers of €10M omzet).
- [ ] Netwerk: kan de server bij de PLC (poort `4840`), en kunnen het Exor-paneel en de pc's bij de server (poort `3000`)? Is het PLC-netwerk gescheiden van het kantoornetwerk?
- [ ] Vast IP-adres voor de server.
- [ ] Interne tijdserver (NTP) voor de server en de PLC.
- [ ] Back-uplocatie (NAS of andere machine). Valt de VM onder hun bestaande back-up?
- [ ] Mailserver of Teams-kanaal voor de alerts.
- [ ] Heeft de server internettoegang? Zo niet: images vooraf bouwen en meeleveren (zie Uitrollen).
- [ ] Voldoende schijfruimte voor de database (2 jaar minuutwaarden en cycli).

### Koppeling afmaken
- [ ] `plc/PRG_Dashboard.st` en `PRG_KPI.st`: alle `TODO_`-namen koppelen aan de echte PLC-signalen (met de PLC-programmeur).
- [ ] IO-Link master (AL1306: OGD550, EB80) koppelen, of de panelen die daarvan afhangen verbergen in de lijnmodus: 7 op Technische dienst en 1 op R&D.
- [ ] Kalibratiegegevens koppelen, of de kalibratiepanelen verbergen: 1 op Operator, 2 op Technische dienst en 10 op R&D. Zonder IO-Link en kalibratie blijven 11 van de 15 panelen op R&D leeg.
- [ ] `db/init/03_seed.sql` controleren tegen de echte machine: apparaten, signalen, warn-/alarmgrenzen, `product.nominal_cycle_s`, `kpi_setting`, levensduur van het gereedschap.
- [x] PLC-verbinding weg is zichtbaar: status `GEEN VERBINDING`, melding op het operatordashboard, telt niet mee in de beschikbaarheid. Werkt ook als Node-RED uit staat.
- [ ] Navragen of de PLC buiten productietijd aan blijft. Gaat hij 's avonds of in het weekend uit, dan gaat de alert "Geen gegevens uit de PLC" elke keer af.
- [ ] Productie deze dienst (operatordashboard) telt cycli, en mist dus stuks die zonder verbinding gemaakt zijn. Overwegen: rekenen met de PLC-teller `kpi_goed_count`.
- [x] Geen dubbele rijen in `cycle`, `machine_state` en `alarm` als Node-RED een query opnieuw verstuurt.

### Uitrollen
- [ ] Images vooraf bouwen en meeleveren (`docker save` / `docker load`, of een registry), zodat er op de server niets gebouwd of gedownload hoeft te worden.
- [ ] Tijdsynchronisatie (NTP) op PLC en server instellen.
- [x] Het databasevolume in de lijnmodus staat los van Compose (`external: true`): `docker compose down -v` wist de echte database niet meer. Eenmalig aanmaken met `docker volume create kerckhaert-lijn_db-data`.
- [x] De PLC-emulator heeft een eigen project en database (`test/emulator.env`), los van de echte lijn.

### Beveiliging
- [x] Geen standaardwachtwoorden in de lijnmodus: zonder ingevulde `.env` start hij niet. De demo werkt nog zonder `.env`.
- [x] Postgres (nu poort `5433`), de Node-RED-editor (`1880`) en de emulator (`4840`) alleen op `127.0.0.1`. Grafana (`3000`) staat als enige open. Niet vertrouwen op `ufw`: poorten die Docker openzet, kunnen daar omheen gaan.
- [ ] PLC alleen-lezen: in de PLC zelf afdwingen (Symbol Configuration en OPC UA-gebruiker), zodat niets op de server naar de machine kan schrijven.
- [x] `statement_timeout` (30 s) en maximaal 20 verbindingen voor `grafana_reader` (`04_grafana_user.sh`).
- [ ] Anonieme Grafana-toegang: akkoord vragen aan Kerckhaert. Iedereen in het netwerk ziet alle dashboards (ook R&D) en kan via Grafana eigen SQL uitvoeren. Dat is alleen lezen, maar wie het bewust doet kan de `statement_timeout` uitzetten en de database vertragen.
- [ ] OPC UA: `None` is acceptabel als het PLC-netwerk gescheiden is. Zo niet: minimaal `Sign`, en het PLC-certificaat vastleggen i.p.v. `automaticallyAcceptUnknownCertificate: true`.
- [ ] Datasource `timescale-test` niet provisionen in productie.
- [ ] Optioneel: HTTPS voor Grafana.

### Versies
- [x] Grafana 12.0.0 upgraden naar 12.4.18 (30-12-2026). 12.4 krijgt updates tot mei 2027; daarna opnieuw upgraden.
- [x] TimescaleDB vastgezet op `2.31.0-pg16`.

## 2. Gegevens veiligstellen

- [ ] Automatische back-up van de database (`pg_dump` of pgBackRest) naar een andere machine/NAS. Ook als de VM al wordt geback-upt.
- [ ] Ook de volumes `grafana-data` (gebruikers, UI-wijzigingen) en `nodered-data` (PKI) en het bestand `.env` back-uppen.
- [ ] Een terugzetting (restore) minstens één keer testen en beschrijven.
- [ ] Databasemigraties invoeren (dbmate, Flyway of genummerde `migrations/*.sql` met een tabel `schema_version`). Nu vraagt elke schemawijziging `down -v` en dat wist alle productiedata. `db/init` alleen nog voor de eerste aanmaak.
- [ ] Besluiten over de schrijfwachtrij van Node-RED: staat in het geheugen, dus een herstart van Node-RED tijdens een database-onderbreking kost data. Accepteren en documenteren, of op schijf bewaren.

## 3. Bewaking

- [ ] Echt contactpunt invullen in `grafana/provisioning/alerting/kpi_alerts.yml` (e-mail of Teams i.p.v. `TODO-contactpunt.invalid`).
- [x] Alert "Geen gegevens uit de PLC" na 5 minuten (`kpi_setting.geen_data_alarm_min`). Wordt pas verstuurd als het contactpunt is ingevuld.
- [ ] Alert als de back-up mislukt of te oud is.
- [ ] Healthchecks toevoegen voor `grafana` en `nodered`.
- [ ] Alert op vrije schijfruimte.
- [ ] Logrotatie instellen in compose (`logging: driver json-file, max-size: 10m, max-file: 3`).

## 4. Controleren en overdragen

- [ ] Cijfers controleren: een paar diensten lang goede stuks, uitval en stilstand vergelijken met handmatige tellingen, voordat iemand op de OEE stuurt.
- [ ] Snelheid testen met minstens een jaar aan gegevens. Tot nu toe alleen getest met ongeveer 6 weken.
- [ ] Runbook voor de technische dienst: herstarten, back-up terugzetten, wachtwoord wijzigen (`ALTER ROLE`), PLC-IP aanpassen, update installeren.
- [ ] Beheer afspreken: wie krijgt de alerts, wie installeert updates, wie controleert de back-ups, en komt er VPN-toegang voor ondersteuning?
- [ ] HR laten nagaan of de ondernemingsraad moet instemmen: de productie per dienst kan herleidbaar zijn tot operators.

## 5. Werkwijze

- [ ] CI (GitHub Actions) die `test/kpi_test.py` en `test/koppeling_test.py` bij elke push draait.
- [ ] Uitrollen via getagde releases i.p.v. een ZIP; afspraak hoe Node-RED-Deploys op de lijnserver (`flows.json`) terug in git komen.

## Voorgestelde volgorde

1. Vragen aan IT uitzetten, afspraak met de PLC-programmeur plannen en Grafana upgraden, zodat het Exor-paneel getest kan worden.
2. Beveiliging, versies en het databasevolume (compose en provisioning).
3. Back-ups met een geteste restore, daarna migraties. Beide klaar voordat er echte gegevens binnenkomen.
4. Verbindingsstatus, de "geen data"-alert en het contactpunt.
5. PLC-`TODO_`s en seeddata afmaken met de PLC-programmeur; panelen zonder gegevens verbergen.
6. Uitrollen op de server en de cijfers een paar diensten controleren.
7. Runbook en overdracht. CI kan tussendoor.
