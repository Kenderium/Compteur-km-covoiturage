# Firmware du boîtier (Raspberry Pi Pico W, MicroPython)

## Installation

1. Installer MicroPython pour **Pico W** : maintenir BOOTSEL en branchant le
   Pico W, puis copier le fichier `RPI_PICO_W-*.uf2` de micropython.org.
2. Dans l'app, onglet **Voitures > Ajouter** : l'app affiche l'identifiant, le
   jeton et le code Bluetooth du boîtier.
3. `cp firmware/config_example.py firmware/config.py`, puis y coller ces valeurs,
   l'adresse du serveur et vos réseaux WiFi.
4. `pip install mpremote` puis `firmware/tools/deploy.sh` (boîtier branché en USB).

Mettre à jour le firmware plus tard : relancer `deploy.sh`. Les trajets déjà
enregistrés (`journal.jsonl`) restent sur le boîtier.

## Utilisation

Deux boutons : **SUIVANT** (menu suivant / annuler) et **OK** (valider).

- **Nouveau trajet** : badge du conducteur, puis badges des passagers, OK pour
  partir. L'écran affiche les km en direct. OK à l'arrivée, puis OK pour
  confirmer. Si le courant est coupé en route, le boîtier propose de reprendre
  le trajet au redémarrage.
- **Historique** : derniers trajets (SUIVANT pour défiler).
- **Synchro WiFi** : envoie les trajets tout de suite. Sinon le boîtier le fait
  seul toutes les 5 minutes quand il voit un WiFi connu et n'est pas en trajet.
- **Scanner badge** : affiche le numéro d'un badge, pour l'associer à une
  personne depuis l'app (onglet Boîtier).
- **Etat** : trajets en attente, km roulés sans badge, satellites GPS, Bluetooth.

### Km comptés sans badge

Le boîtier est alimenté par la voiture : dès qu'elle roule, il compte les km,
même si personne n'a badgé. Hors trajet, ces km sont regroupés par segment :
un segment se termine après `DRIVE_IDLE_S` secondes à l'arrêt (3 minutes par
défaut, dans `config.py`) ou à la coupure du contact, puis il est envoyé au
serveur comme les trajets. Ils servent à estimer le carburant restant, et
sont à la charge de celui qui paie le plein suivant. Quand un trajet badgé
démarre, c'est lui qui compte les km.

Les trajets et ces segments gardent leur **parcours** (un point tous les
200 m environ, 250 points au plus), visible dans l'app, onglet Trajets.

Les frais ne se calculent plus sur le boîtier : les pleins se saisissent dans
l'app et les soldes sont calculés par le serveur.

## LoRaWAN : suivre la voiture sans WiFi (facultatif)

Avec un petit modem LoRaWAN, le boîtier envoie à distance, par le réseau
communautaire **The Things Network** (TTN, gratuit) :

- sa **position** toutes les 5 minutes quand la voiture roule, puis une
  dernière fois après 1 minute à l'arrêt ;
- un **résumé de chaque trajet** badgé (km, durée, conducteur, passagers).

Le serveur les affiche aussitôt dans l'app (carte « En direct », trajets
marqués « provisoire ») et dans Home Assistant. Le WiFi reste indispensable
pour le reste : à la prochaine synchro, le trajet complet (parcours GPS
compris) remplace le résumé provisoire.

Le boîtier se coupe avec le contact : une voiture garée n'émet plus. Sa
position est celle envoyée à l'arrêt ou à la fin du trajet.

### Matériel

- Module **RAK3172** (puce STM32WL, firmware RUI3 d'origine), par exemple sur
  la carte d'évaluation RAK3272S : environ 10 à 15 €.
- Une **antenne 868 MHz** (fouet ou adhésive pour vitre, 5 à 10 €), posée
  près du pare-brise comme le GPS. Sous le tableau de bord, la portée chute.

| RAK3172 | Pico W |
|---|---|
| RX (UART2) | GP0 (TX de l'UART0) |
| TX (UART2) | GP1 (RX de l'UART0) |
| 3V3, GND | 3V3, GND |

GP0 et GP1 étaient ceux de l'ancien module Bluetooth HC-05. Le modem consomme
environ 100 mA pendant une émission, ce que le régulateur du Pico W supporte.

### Mise en route

1. **Couverture** : vérifiez sur [ttnmapper.org](https://ttnmapper.org)
   qu'il y a des passerelles TTN sur vos trajets habituels.
2. **TTN** : créez un compte sur [console.cloud.thethings.network](https://console.cloud.thethings.network)
   (cluster Europe), une application (par exemple `carpox`), puis un *end
   device* : bande **Europe 863-870 MHz (SF9 for RX2)**, LoRaWAN 1.0.3,
   activation **OTAA**. Le **DevEUI** est imprimé sur le module (il s'affiche
   aussi sur l'écran « Etat » du boîtier) ; JoinEUI `0000000000000000` ;
   générez l'**AppKey**.
3. **Boîtier** : dans `config.py`, `LORA_ENABLED = True`, puis collez
   `LORA_APP_EUI` (JoinEUI) et `LORA_APP_KEY`. Redéployez avec `deploy.sh`.
   L'écran « Etat » affiche `LoRa: ok` une fois connecté.
4. **Serveur** : choisissez un secret (par exemple `openssl rand -hex 24`)
   et définissez `CARPOX_LORAWAN_SECRET` dans le service (voir
   `server/deploy/carpox.service`), puis redémarrez-le.
5. **Webhook TTN** : dans l'application TTN, *Integrations > Webhooks > Add
   webhook > Custom webhook*. Format **JSON**, adresse de base
   `https://votre-serveur`, en-tête supplémentaire `Authorization` =
   `Bearer <le secret>`, et cochez seulement **Uplink message** avec le
   chemin `/api/lorawan/ttn`.
6. **App** : onglet **Réglages** de la voiture, champ **DevEUI LoRaWAN**.
7. Facultatif : collez `tools/ttn-formatter.js` dans *Payload formatters >
   Uplink* pour lire les trames en clair dans la console TTN.

### Réglages (`config.py`)

| Réglage | Défaut | Rôle |
|---|---|---|
| `LORA_INTERVAL_S` | 300 | une position toutes les N secondes en roulant |
| `LORA_STOP_S` | 60 | position « à l'arrêt » après N secondes immobile |
| `LORA_DR` | 3 (SF9) | débit radio ; 2 (SF10) porte plus loin mais coûte deux fois plus de temps d'émission |

TTN autorise 30 secondes d'émission par jour et par boîtier. Une trame dure
environ 0,2 s en SF9 : 2 heures de route par jour en consomment environ 6 s.
Le boîtier tient le compte sur 24 heures et laisse tomber des positions
plutôt que de dépasser la limite (les fins de trajet sont prioritaires).

Les trames (12 octets chacune) sont décrites dans `core/carpox_core/lora.py`.

## Organisation

```
main.py              démarrage
config_example.py    modèle de configuration (config.py n'est pas versionné)
carpox/app.py        écrans et boucle principale (non bloquante)
carpox/gps.py        lecture du GPS sur l'UART
carpox/trip.py       trajet en cours, km via carpox_core.geo
carpox/drive.py      km roulés sans badge
carpox/track.py      parcours simplifié (points GPS)
carpox/journal.py    trajets numérotés, stockés en JSON lines
carpox/wifi.py       synchro WiFi
carpox/ble.py        Bluetooth BLE (service Nordic UART)
carpox/lora.py       LoRaWAN : modem RAK3172 (AT), choix et cadence des trames
carpox/odometer.py   km totaux comptés par le boîtier (envoyés par LoRaWAN)
carpox/protocol.py   commandes Bluetooth (AUTH, STATUS, EVENTS, APPLY, BADGE, LASTSCAN)
carpox/sync.py       protocole de synchro commun au WiFi et au Bluetooth
lib/                 pilotes GPS (micropyGPS), RFID (mfrc522), écran (ssd1306)
tests/               tests sous CPython, avec une simulation du matériel
```

`deploy.sh` copie aussi `core/carpox_core/geo.py` (calcul des distances) et
`core/carpox_core/lora.py` (trames LoRaWAN).

## Sécurité

- Le jeton du boîtier ne sert qu'à envoyer ses trajets. S'il est perdu,
  régénérez-le dans l'app (onglet Membres) et mettez à jour `config.py`.
- Le Bluetooth demande le code à 6 chiffres de la voiture ; après 5 codes faux
  il faut se reconnecter. La liaison BLE n'est pas chiffrée : elle ne transporte
  que des trajets et des noms de badges, jamais de mot de passe.
- Utilisez une adresse `https://` pour le serveur.
