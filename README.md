# Minerva retrieval plugin

A Romdex retrieval plugin (contract v1.2) that finds games in the [MiNERVA Archive](https://minerva-archive.org)'s
No-Intro and Redump torrents and downloads just their files with your [qBittorrent](https://www.qbittorrent.org).
It's up to you to fetch only games you're allowed to download.

It runs beside [Romdex](https://github.com/Dextrd/Romdex) as a container of its own, which Romdex reaches over the
[retriever contract](https://github.com/Dextrd/Romdex/blob/main/docs/guide/writing-a-retriever-plugin.md). It's
built on [romdex-retriever-kit](https://github.com/Dextrd/romdex-retriever-kit) and
[romdex-retriever-qbit-kit](https://github.com/Dextrd/romdex-retriever-qbit-kit).

## What it does

Minerva keeps what Myrient had as torrents: one for each folder of a collection, such as No-Intro's
`Nintendo - Game Boy` or Redump's `Sony - PlayStation 2`, each with one zip for each dump, named as its DAT names it.

- **Folders.** Reads each collection's list of folders from Minerva's Browse pages, with each folder's torrent, and
  where Minerva's .torrent files are, which follows Minerva's new releases. They're read again every **Check for new
  torrents every** hours, or with **Refresh lists**; when they can't be, the lists from before are used.
- **Search.** Looks in the folder named as the game's system, such as `Nintendo - Game Boy`; failing that, in those
  named for it with more, such as `Nintendo - Nintendo DS (Decrypted)` or `Nintendo - GameCube - NKit RVZ`; failing
  those, in the folders Minerva's own search finds the game in. Each folder's .torrent file is read once and kept, and
  read again only when the folder's torrent changes, so later searches don't reach Minerva at all.
  - A zip named as one of the game's dumps, such as `Pixel Pond (USA).zip`, is offered with a score of 1, the dump
    you'd want most first. Minerva gives no checksums, so none is `verified` until Romdex checks what arrives.
  - A game no verifier lists is found by its name without what's in brackets, with a score of 0.8; not when you take
    verified dumps only.
  - A game's updates and DLC aren't offered: these collections hold games.
- **Fetch.** Adds the folder's torrent to qBittorrent stopped, with the `romdex` category and tag, turns off every
  file but the game's, starts it, and reports progress. When the game's zip is done, it's copied to staging, leaving
  qBittorrent to seed; as a reflink where the filesystem can make one. A torrent already in qBittorrent keeps its
  files, and gets the game's added. Romdex then works out what arrived from its checksums, and files only what it can
  verify.
- **Cancel.** Removes a torrent it added, with what it downloaded, unless another fetch is using it.

Each search writes the folders it looked in to the container's log (`docker logs romdex-retriever-minerva`).

## Settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `groups` | `No-Intro, Redump` | Minerva's collections to look in, in order. |
| `qbittorrentUrl` | `http://qbittorrent:8080` | qBittorrent's Web UI. |
| `qbittorrentUsername`, `qbittorrentPassword` | | Leave empty when qBittorrent lets this plugin in without logging in. |
| `category` | `romdex` | The qBittorrent category torrents are added with. |
| `savePath` | `/downloads/romdex` | Where qBittorrent saves them, as qBittorrent sees it. |
| `downloadsFolder` | | The same folder as this plugin sees it, when it's mounted somewhere else. |
| `afterwards` | `keep` | `keep` leaves the torrent seeding; `remove` takes it out, with its files, once Romdex has a copy. |
| `reflinks` | on | Copies into staging as reflinks, which share disk space with what qBittorrent seeds. |
| `refreshHours` | `24` | How often the collections' folders are read again. `0` reads them only on **Refresh lists**. |
| `torrentsUrl` | | Where the .torrent files are. Empty reads it from Minerva's site. |
| `siteUrl` | `https://minerva-archive.org` | Change it only to use a mirror. |

### Checks

- **Check reflinks** says whether files can share their disk space from qBittorrent's downloads to staging.
- **Refresh lists** reads the collections' folders, and where their .torrent files are, again now.

## Adding it to Romdex

Add this under `services:` in the compose file you run Romdex with, beside `core` and `igir-worker`, so it shares
their `staging` volume:

```yaml
  retriever-minerva:
    image: ghcr.io/dextrd/romdex-retriever-minerva:latest
    container_name: romdex-retriever-minerva
    user: "${PUID:-1000}:${PGID:-1000}"
    restart: unless-stopped
    volumes:
      - staging:/staging
      - minerva-cache:/cache
      - ${DOWNLOADS_PATH:-./downloads}:/downloads:ro
```

and `minerva-cache:` under `volumes:` at the end of the file. `DOWNLOADS_PATH` is qBittorrent's downloads folder,
which qBittorrent mounts at `/downloads` too. Then start it with `docker compose up -d`, and add
`http://retriever-minerva:8080` under Settings → Plugins in Romdex. `latest` follows each release; to choose when it
changes, use a version such as `0.1` or `0.1.0` instead.

Where qBittorrent mounts its downloads somewhere else, say at `/data` with torrents in `/data/torrents`, set **Save
folder** to the path qBittorrent sees (`/data/torrents/romdex`) and **Save folder for this plugin** to the path the
plugin sees (`/downloads/romdex`).

The cache holds the folder lists and the .torrent files of the folders searched: a few megabytes for most systems,
about 25 MB for the PlayStation 2's. Environment variables: `STAGING_ROOT` (default `/staging`), `CACHE_ROOT`
(default `/cache`) and `PARALLEL_FETCHES` (default `2`).

## Tests

```bash
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest
```

The tests answer for Minerva and qBittorrent with fakes, so they need neither.

## Licence

MIT.
