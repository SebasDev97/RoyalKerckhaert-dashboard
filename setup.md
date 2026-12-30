# Installatiehandleiding lijndashboard

Deze handleiding is voor iedereen die het dashboard op een **Windows-computer** wil installeren,
zonder technische kennis. Volg de stappen van boven naar beneden. Je typt maar een paar korte
opdrachten, en die kun je gewoon kopiëren en plakken.

> **In het kort:** Docker Desktop installeren → projectmap neerzetten → één opdracht uitvoeren →
> in de browser naar **http://localhost:3000** gaan.

---

## Wat is dit?

Het dashboard laat zien hoe de hoefijzerlijn draait: productie, storingen, onderhoud en kalibraties.
Het bestaat uit drie onderdelen, die allemaal vanzelf samen opstarten:

| Onderdeel | Wat doet het? |
|---|---|
| **Database** | slaat alle meetgegevens op |
| **Grafana** | de website met de dashboards |
| **Simulator** of **Node-RED** | levert de gegevens: de simulator verzint realistische demodata, Node-RED leest de echte machine (PLC) uit |

Je hoeft deze onderdelen niet los te installeren. Het programma **Docker** regelt dat voor je.

Er zijn twee manieren om het te gebruiken:

- **Demomodus** (hoofdstuk 1 t/m 7): met verzonnen gegevens, om het dashboard te bekijken en uit te
  proberen. Hier begin je altijd mee.
- **Lijnmodus** (hoofdstuk 8): met de echte gegevens van de machine. Hier heb je wat hulp bij nodig van
  iemand die de PLC kent.

---

## 1. Wat heb je nodig?

- Een computer met **Windows 10 of 11** (64-bit).
- Minimaal **8 GB werkgeheugen** en ongeveer **10 GB vrije schijfruimte**.
- **Internet** tijdens de eerste installatie (daarna niet meer nodig).
- **Beheerdersrechten** op de computer (om Docker te installeren). Vraag dit zo nodig aan de IT-afdeling.
- De **projectmap** met de bestanden van het dashboard (zie stap 3).

---

## 2. Docker Desktop installeren

Docker is het programma dat alle onderdelen van het dashboard laat draaien.

1. Ga naar **https://www.docker.com/products/docker-desktop/** en klik op
   **Download for Windows**.
2. Open het gedownloade bestand (*Docker Desktop Installer.exe*) en volg de installatie. Laat alle
   standaardinstellingen staan (het vinkje bij **WSL 2** moet aan blijven).
3. De installatie kan vragen om **WSL** te installeren of bij te werken. Zeg *ja*. Herstart de computer
   als daarom gevraagd wordt.
4. Start **Docker Desktop** via het Startmenu. De eerste keer moet je de voorwaarden accepteren. Een
   account aanmaken is **niet** nodig: kies *Skip* of *Continue without signing in*.
5. Wacht tot Docker klaar is. Linksonder in het Docker-venster staat dan **Engine running** (groen).
6. Aanrader: zet in Docker Desktop bij **Settings** (tandwiel rechtsboven) > **General** het vinkje aan bij
   **Start Docker Desktop when you sign in to your computer**. Dan start het dashboard vanzelf op
   als de computer aangaat.

> **Lukt het niet?** Docker heeft *virtualisatie* nodig, en die moet aanstaan in de BIOS van de computer.
> Docker meldt dat zelf als het niet zo is. Vraag in dat geval de IT-afdeling om hulp.

---

## 3. De projectmap neerzetten

Je hebt de map met de dashboardbestanden nodig. Die krijg je op een van deze manieren:

- **Van een collega**, bijvoorbeeld als ZIP-bestand of op een USB-stick.
- **Via GitHub**: open de projectpagina, klik op de groene knop **Code** en kies **Download ZIP**.

Pak het ZIP-bestand uit: rechtermuisknop op het bestand > **Alles uitpakken**. Zet de map op een vaste
plek, bijvoorbeeld in **Documenten**, en verplaats hem daarna niet meer.

Controleer dat je in de map onder andere deze bestanden ziet: `docker-compose.yml`, `README.md` en
de mappen `db`, `grafana` en `simulator`.

> **Let op bij uitpakken:** soms maakt Windows een map in een map (bijvoorbeeld
> `RoyalKerckhaert-dashboard-main\RoyalKerckhaert-dashboard-main`). Gebruik de map waarin je
> `docker-compose.yml` ziet staan.

---

## 4. Een opdrachtvenster openen in de projectmap

De opdrachten in deze handleiding typ (of plak) je in een **opdrachtvenster**. Dat moet geopend
worden **in de projectmap**.

1. Open de projectmap in de **Verkenner** (de map waarin je `docker-compose.yml` ziet).
2. Klik met de rechtermuisknop op een lege plek in de map en kies **Openen in Terminal**.
   - Zie je die optie niet (Windows 10)? Klik dan bovenin op de **adresbalk** van de Verkenner, typ
     `cmd` en druk op **Enter**.

Er verschijnt een zwart of blauw venster waarin je tekst kunt typen. Een opdracht voer je uit door hem te
plakken (rechtermuisknop of **Ctrl + V**) en op **Enter** te drukken.

---

## 5. Het dashboard starten (demomodus)

Zorg dat Docker Desktop draait (zie stap 2.5). Typ dan in het opdrachtvenster:

```
docker compose up -d
```

en druk op Enter.

- **De eerste keer duurt dit een paar minuten**: Docker downloadt de onderdelen (ongeveer 1 GB) en
  maakt de database aan. Je ziet regels voorbijkomen met `Pulling`, `Building` en uiteindelijk
  `Started`. Als het opdrachtvenster weer stil staat, is het klaar.
- Daarna maakt de simulator op de achtergrond **14 dagen aan voorbeeldgegevens** aan. Dat duurt nog
  ongeveer een halve minuut. Daarna draait hij live mee.

Je kunt het opdrachtvenster nu sluiten. Het dashboard blijft draaien.

> **Windows-firewall:** krijg je een melding of Docker toegang mag tot het netwerk? Kies **Toegang
> toestaan** (privénetwerken is genoeg).

---

## 6. Het dashboard openen

1. Open een webbrowser (Edge, Chrome of Firefox).
2. Ga naar **http://localhost:3000**
3. Je ziet direct het **operatordashboard**. Bekijken kan zonder in te loggen. Wil je iets
   aanpassen, log dan in (rechtsboven **Sign in**):
   - gebruikersnaam: `admin`
   - wachtwoord: `admin`
4. Grafana vraagt misschien om een nieuw wachtwoord. Kies er een en schrijf het op, of klik op **Skip**.
5. Klik links in het menu op **Dashboards** en open de map **Kerckhaert lijn**.

| Dashboard | Voor wie |
|---|---|
| **Lijn – Operator** | de operator aan de lijn (ook de startpagina) |
| **Lijn – Productie** | productieleiding: stuks per uur, uitval, OEE |
| **Lijn – Technische dienst** | storingen, ventielen, motoren, sensoren |
| **Lijn – Onderhoud** | slagen, draaiuren, levensduur gereedschap |
| **Lijn – R&D** | kalibraties en productieanalyse |

Rechtsboven in elk dashboard kies je de **periode** (bijvoorbeeld *Last 24 hours* of *Last 7 days*).

> Alle gegevens in de demomodus zijn **verzonnen** door de simulator. Ze lijken echt, maar komen niet van
> de machine.

---

## 7. Dagelijks gebruik

### Starten en stoppen

Je hoeft het dashboard niet elke dag te starten. Zolang Docker Desktop draait, draait het dashboard
mee, ook na een herstart van de computer (als je stap 2.6 hebt gedaan).

Toch handmatig stoppen of starten? Open een opdrachtvenster in de projectmap (stap 4):

| Wat wil je? | Opdracht |
|---|---|
| Stoppen (gegevens blijven bewaard) | `docker compose stop` |
| Weer starten | `docker compose up -d` |
| Kijken of alles draait | `docker compose ps` |

Je kunt dit ook in **Docker Desktop** zelf doen: onder **Containers** staat het project met een
start- en stopknop.

### Op een andere computer of op het Exor-paneel bekijken

Andere computers in hetzelfde netwerk kunnen het dashboard ook openen. Gebruik dan in plaats van
`localhost` het **IP-adres** van de computer waarop het dashboard draait.

1. Zoek het IP-adres op van de computer met het dashboard: open een opdrachtvenster, typ `ipconfig`
   en druk op Enter. Kijk bij **IPv4-adres** (bijvoorbeeld `192.168.1.25`).
2. Typ op de andere computer in de browser: `http://192.168.1.25:3000` (met jouw IP-adres).
3. Voor het **Exor-paneel** aan de lijn gebruik je dit adres. Het toont het operatordashboard
   op het hele scherm, zonder menu's en zonder in te loggen:

```
http://192.168.1.25:3000/d/kh-operator/lijn-operator?orgId=1&kiosk&hideLogo
```

> **Tip:** vraag de IT-afdeling om een **vast IP-adres** voor de computer met het dashboard. Anders kan
> het adres veranderen en ziet het paneel ineens niets meer.

### Opnieuw beginnen met de demo

Wil je de demo helemaal leegmaken en opnieuw beginnen? **Let op: dit wist alle gegevens**, ook
wachtwoorden en wijzigingen die je in Grafana hebt gemaakt.

```
docker compose down -v
docker compose up -d
```

---

## 8. De echte lijn aansluiten (lijnmodus)

In de lijnmodus leest het programma **Node-RED** de gegevens uit de PLC van de machine, in plaats van
de simulator. De dashboards blijven precies hetzelfde.

> **Hulp nodig:** voor deze stap moet eerst het PLC-programma worden aangepast (de bestanden in de map
> `plc`). Dat doet iemand die de PLC kent, met de uitleg in **KOPPELING.md**. Hieronder staat alleen
> wat je zelf op de computer doet. Vraag die persoon om het **IP-adres van de PLC**.

De lijnmodus heeft een **eigen, lege database**. De demogegevens blijven apart bewaard en raken niet
vermengd met echte gegevens.

### 8.1 Demo stoppen

Open een opdrachtvenster in de projectmap en typ:

```
docker compose down
```

(Zonder `-v`: de demogegevens blijven bewaard voor later.)

### 8.2 Instellingenbestand maken

De wachtwoorden en het adres van de PLC zet je in een bestand met de naam **`.env`** (met een punt
vooraan, zonder verdere extensie). Er staat een voorbeeld in de map: `.env.example`.

1. Maak een kopie met de juiste naam. Typ in het opdrachtvenster:

   ```
   copy .env.example .env
   ```

2. Open het bestand in Kladblok:

   ```
   notepad .env
   ```

3. Pas het bestand zo aan:
   - Haal bij de regels `#COMPOSE_PATH_SEPARATOR=;` en `#COMPOSE_FILE=...` het **`#`-teken vooraan**
     weg. Verander verder niets aan die twee regels.
   - Vul de andere regels in achter het `=`-teken, zonder spaties en zonder aanhalingstekens:

| Regel | Wat vul je in? |
|---|---|
| `POSTGRES_PASSWORD=` | zelfgekozen wachtwoord voor de database |
| `GRAFANA_DB_PASSWORD=` | zelfgekozen wachtwoord (intern gebruik) |
| `KOPPELING_DB_PASSWORD=` | zelfgekozen wachtwoord (intern gebruik) |
| `GRAFANA_ADMIN_PASSWORD=` | wachtwoord om in te loggen op de dashboards |
| `NODERED_ADMIN_PASSWORD=` | wachtwoord voor de Node-RED-editor |
| `NODERED_CREDENTIAL_SECRET=` | een willekeurige lange tekst, bijvoorbeeld `kh-lijn-8f2k9x` |
| `OPCUA_ENDPOINT=` | adres van de PLC, bijvoorbeeld `opc.tcp://192.168.1.10:4840` |
| `OPCUA_SECURITY_MODE=` en `OPCUA_SECURITY_POLICY=` | laten staan op `None`, tenzij de PLC-programmeur iets anders zegt |
| `OPCUA_USER=` en `OPCUA_PASSWORD=` | leeg laten, tenzij de PLC-programmeur een gebruiker heeft aangemaakt |

4. Gebruik in de wachtwoorden alleen letters, cijfers, `-` en `_`. Vul ze **allemaal** in: anders start de
   lijnmodus niet.
5. Sla op met **Ctrl + S** en sluit Kladblok.

> **Bewaar de wachtwoorden op een veilige plek.** De databasewachtwoorden werken alleen als je ze invult
> **vóórdat** je de lijnmodus voor het eerst start. Later aanpassen kan alleen met hulp van een technicus.
>
> **Gebruik Kladblok**, niet Word of WordPad: die voegen opmaak toe en dan werkt het bestand niet meer.

### 8.3 Lijnmodus starten

Maak eerst de opslag voor de database aan. Dit hoeft maar **één keer**:

```
docker volume create kerckhaert-lijn_db-data
```

Start daarna de lijnmodus:

```
docker compose up -d --build
```

Dankzij de regel `COMPOSE_FILE` in `.env` start nu automatisch de lijnmodus (Node-RED in plaats van de
simulator). De eerste keer duurt dit een paar minuten.

### 8.4 Controleren of het werkt

1. Open **http://localhost:3000** en log in met `admin` en het `GRAFANA_ADMIN_PASSWORD` uit stap 8.2.
   De dashboards beginnen **leeg** en vullen zich vanaf nu met echte gegevens. Na een paar minuten zie
   je de eerste waarden.
2. Open de Node-RED-editor op **http://localhost:1880**, op de computer waarop het dashboard draait (dit werkt
   niet vanaf een andere computer) (gebruiker `admin`, wachtwoord
   `NODERED_ADMIN_PASSWORD`). Onder het blok **OPC UA lezen** hoort een **groen** bolletje te staan met
   *verbonden*.
   - **Rood** (*geen verbinding*): het adres van de PLC klopt niet, of de PLC is niet bereikbaar via het
     netwerk.
   - **Geel**: er is verbinding, maar sommige gegevens kunnen niet gelezen worden. Geef dit door aan de
     PLC-programmeur (zie KOPPELING.md, hoofdstuk 3).

> Nog niet aangesloten in de lijnmodus: de **IO-Link master** (OGD550-sensor en EB80-ventielen) en de
> **kalibratiegegevens**. De panelen daarvoor blijven voorlopig leeg. Dat is normaal.

### Terug naar de demo

Open `.env` weer met `notepad .env` en zet een `#` vóór de regels `COMPOSE_PATH_SEPARATOR` en
`COMPOSE_FILE`. Sla op en typ:

```
docker compose -f docker-compose.yml -f docker-compose.lijn.yml down
docker compose up -d
```

---

## 9. Problemen oplossen

| Probleem | Oplossing |
|---|---|
| *'docker' wordt niet herkend als een interne of externe opdracht* | Docker Desktop is niet geïnstalleerd of nog niet gestart. Start Docker Desktop, wacht op **Engine running**, sluit het opdrachtvenster en open een nieuw. |
| *Cannot connect to the Docker daemon* of *error during connect* | Docker Desktop draait niet. Start het en wacht tot het klaar is. |
| *no configuration file provided* | Het opdrachtvenster staat niet in de projectmap. Open het opnieuw zoals in stap 4. |
| *port is already allocated* / *address already in use* | Een ander programma gebruikt poort 3000, 5433 of 1880. Vaak draait de demo nog terwijl je de lijnmodus start (of andersom): stop die eerst (stap 8.1). Anders: herstart de computer en probeer opnieuw. |
| *required variable … is missing a value* | In `.env` is een wachtwoord niet ingevuld. De melding noemt welk (stap 8.2). |
| *external volume "kerckhaert-lijn_db-data" not found* | De opslag voor de database is nog niet aangemaakt (stap 8.3). |
| http://localhost:3000 opent niet | Wacht een minuut na het starten. Controleer met `docker compose ps` of alles op *running* staat. |
| Dashboard is leeg (demomodus) | Kijk of de periode rechtsboven goed staat, bijvoorbeeld *Last 24 hours*. Direct na de eerste start kan het een minuut duren. |
| Machinestatus is *GEEN VERBINDING* | Er komen geen gegevens binnen. Staat de PLC aan? Kijk daarna in Node-RED (stap 8.4). In de demo: kijk met `docker compose ps` of *simulator* draait. |
| Dashboard is leeg (lijnmodus) | Kijk in Node-RED of de verbinding met de PLC groen is (stap 8.4). |
| Wachtwoord van Grafana vergeten | Vraag een technicus. In de demo kun je ook alles wissen en opnieuw beginnen (hoofdstuk 7). |
| Andere computer of Exor-paneel kan het dashboard niet openen | Controleer het IP-adres en of beide apparaten in hetzelfde netwerk zitten. De Windows-firewall kan poort 3000 blokkeren: vraag de IT-afdeling deze open te zetten. |
| Docker Desktop is traag of de computer wordt traag | Docker gebruikt veel werkgeheugen. Sluit andere zware programma's, of vraag de IT-afdeling om een computer met meer geheugen. |

### Hulp vragen

Kom je er niet uit? Stuur dan de uitvoer van deze opdrachten mee naar degene die je helpt:

```
docker compose ps
docker compose logs --tail 100
```

Selecteer de tekst in het opdrachtvenster met de muis, kopieer met **Ctrl + C** (of rechtermuisknop) en
plak hem in een e-mail of Teams-bericht.

---

## Meer informatie

- **README.md**: overzicht van het project, de dashboards en de database.
- **KOPPELING.md**: technische uitleg over de koppeling met de PLC (voor de PLC-programmeur).
- **KPI_SCHEMA.md**: hoe de productie- en onderhoudscijfers berekend worden.
