# Local Connect

Your own home for the drives of a comma device. It receives them in your home network and shows them in the browser. Your drives never leave the house.

It works with the **local connect** setting of [psierra117/openpilot](https://github.com/psierra117/openpilot), a fork of sunnypilot. It doesn't work with stock openpilot or sunnypilot.

This is a hobby project, not affiliated with comma.ai or sunnypilot.

![Overview](docs/overview.png)

<details>
<summary>More pictures</summary>

![Statistics](docs/statistics.png)
![A drive](docs/drive.png)
![Settings](docs/settings.png)
<img src="docs/phone.png" alt="On a phone" width="500">

</details>

The pictures show made-up drives between made-up places. `tools/demo.py` shows the same page on your own computer, see [Try it](#try-it-without-a-device).

## What it does

* **Overview:** last drive, last 7 days, bookmarks and storage.
* **Drives:** video, timeline, speed with set speed and limit, map, events, clips and every single file.
  Recordings with less than an hour and a half between them are one drive. Parts without video are hatched.
* **Statistics:** distance, engaged share, overrides, speeds, events, routes, records and a map of all drives.
* **Storage:** nothing is deleted unless you set a limit. Then the videos and large logs of the oldest minutes go first and the parts around bookmarks stay. The small logs stay as long as possible, so old drives keep their statistics and map.
* **Local Link:** shows the device's status, changes its settings, backs them up and loads its maps again, see [below](#local-link).
* **Transfer:** shows how far the device is with sending.
* **Changelog:** under Settings. The server loads it from GitHub when you open it. Apart from updates, that is the only thing it gets from the internet, and it works without.
* The page is in English or German, like your browser. Speeds are in km/h.

One server takes one device. If you pair a second one, its drives end up in the same folder.

## What you need

* A computer or NAS that is always on, with Docker and Docker Compose, in the same network as the device. 1 GB of free memory is plenty.
* Space: a minute of driving takes roughly 80 MB.

## Set up

1. Get the files and create the settings:
   ```
   git clone https://github.com/psierra117/local-connect.git
   cd local-connect
   cp .env.example .env
   ```
2. Create a folder for the drives. It and the folder `config` have to belong to the user whose numbers `id -u` and `id -g` show.
3. Fill in `.env`: the folder for the drives and the two numbers.
4. Optional, for map and place names: download your area. The four numbers are west, south, east and north in degrees, [bboxfinder.com](http://bboxfinder.com) helps to find them. This is Iceland:
   ```
   tools/get-map.sh -24.6,63.2,-13.4,66.6
   ```
5. Start it. The log has to say "Local Connect is running".
   ```
   docker compose up -d --build
   docker logs local-connect
   ```
6. Open `https://<address of the server>:8448`. The browser warns you because the server made its certificate itself. Then create the first user. Do this right away: until then, anybody in your network could.

### Synology

* Install *Container Manager* and turn on SSH for the setup. The commands need `sudo docker ...`.
* If the log says `Permission denied: '/data'`, the folder only has Synology's own permissions. This gives it normal ones: `chmod 700 /volume1/<folder of the drives>`
* If a firewall is on, allow TCP port 8448 in the home network.

## Pair the device

The device needs a branch of the fork with **local connect**: `sunny-mqb` or `TSR-MQB`, see [its README](https://github.com/psierra117/openpilot).

1. On the page, press **Pair comma** under Settings. The device can find the server for the next 10 minutes.
2. On the comma four, open the network settings, set **connect service** to **local connect**, tap **local connect** and then **find my server**. Or turn on **Pair New Server** under additional settings, Device, or in the sunnylink app.
3. Both show a code. If it's the same, confirm it on the page.

The device sends when the car is off and it's in your home Wi-Fi.

If the search finds nothing, for example because the server is in another network segment, enter its IPv4 address with **enter address**.

## Local Link

The page can also show the device and change something on it. This is off until you turn on **Local Link (Experimental)** on the device itself, under additional settings, Developer. It can't be turned on from outside.

* **Status:** version, branch, free space, temperature and voltage.
* **Settings:** the same ones with the same rules as on the device. Some ask before they change.
* **Backups:** once a day if something has changed, and with a button. The last 30 stay. Before one is restored, the page shows what differs.
* **Maps:** from when sunnypilot's map, the secure areas and the signs for junctions are, and loading them again. Only numbers are shown, no places. You can also upload your own map there (a `.tar.gz` with the tiles in `offline`, and their SHA-256 in `SHA256SUMS` as its first file) and install it on the device. The last 2 stay on the server, so it needs room for them in `config/`.
* **TSR:** only with the branch `TSR-MQB`. What is installed, how far compiling is, and new networks. The networks in use stay until the new ones are compiled and checked. The last 5 stay on the server.

It only works while the car is off and the device is in your home Wi-Fi. The device asks the server, nothing listens on the device. Nothing is kept for later: if the device doesn't answer within some seconds, nothing happens.

Everybody who can log in to this page can then change the settings of the device, so only give a user to people you trust with your car. SSH, ADB, pairing and the test modes can't be changed or backed up here.

## Update

**With a button:** press **Check for updates** under Settings. The server looks at the branch `main` of this repository, only when you press it. If there is a new version, the page shows what has changed and offers to install it. The server compares every file, tries the new version and restarts. If it doesn't stay up, the version before comes back. Drives, pairing and settings stay.

**Without internet:** put the new version into the folder `LC_UPDATE` from `.env`, over the network share for example. The page then offers it in the same way.

Whoever can write to this repository or to that folder decides what the server runs, so only share the folder with people you trust.

**By hand:** `git pull && docker compose up -d --build`

The button can't change the container itself. If a version needs that, the page says so and it has to be done by hand.

## Good to know

* More users can be added under Settings. Everybody has the same rights.
* Forgot the password? Delete `config/users.json` and restart the server. The page then asks for a new user.
* `config/` contains users, certificate, pairing, limit, bookmarks, and the backups, networks and maps of Local Link. Keep it. Without it the device has to be paired again.
* The server uses HTTPS and passwords, but it's made for the home network. Don't open its port to the internet, use a VPN.
* Map and place names come from the file on your server, no request goes to a map service.
* The large videos are HEVC. Not every browser can play them, the small one always works.

## Try it without a device

With Python 3.12 or newer, pycapnp, zstandard, ffmpeg and openssl:
```
python3 tools/demo.py
```
Then open `https://127.0.0.1:8448`, user `demo`, password `demo-demo`. It makes up some months of drives in a temporary folder and removes them when you stop it with Ctrl+C.

## Tests

`FORK=/path/to/openpilot tests/run.sh` tests the server with the real client of the fork. It needs Python 3.12 or newer, pytest, pycapnp, zstandard, ffmpeg and openssl. Without `FORK` only the update and the texts are tested.

Before a release: raise the number in `VERSION`, describe it in `web/CHANGELOG.md` and run `python3 update.py`. Raise `IMAGE` if the `Dockerfile` or `start.py` has changed.

## License

Our own code is under the [MIT license](LICENSE). It doesn't cover other people's work:

* `schema/` and the look of the signs come from [openpilot and opendbc](https://github.com/commaai/openpilot) (MIT) and [sunnypilot](https://github.com/sunnypilot/sunnypilot).
  This software is licensed under a custom license requiring permission for use.
  This project uses software from Haibin Wen and SUNNYPILOT LLC and is licensed under a custom license requiring permission for use.
  So commercial, for-profit or closed source use needs their permission.
* [MapLibre GL JS](https://github.com/maplibre/maplibre-gl-js), [PMTiles](https://github.com/protomaps/PMTiles) and [Protomaps Basemaps](https://github.com/protomaps/basemaps) (BSD-3-Clause), the fonts Inter and Noto Sans (OFL).
* Map data © [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors (ODbL). It is not part of this repository.

The license texts are in `licenses/`.
