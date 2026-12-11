"""The MiNERVA Archive's site, as far as this plugin uses it.

Minerva keeps Myrient's collections as torrents, one for each folder of a collection, such as No-Intro's
`Nintendo - Game Boy`, each holding one zip for each dump, named as its DAT names it. Each collection's browse page
lists its folders with the info hash of each folder's torrent, and the .torrent files are at an address that names the
release, such as `/assets/Minerva_Myrient_v0.3/Minerva_Myrient - No-Intro - Nintendo - Game Boy.torrent`.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx

USER_AGENT = "Romdex-retriever-minerva/0.1 (+https://github.com/Dextrd/romdex-retriever-minerva)"
SITE = "https://minerva-archive.org"

# A folder on a collection's browse page: its name, its size, and the buttons after them, one of which has its magnet.
_FOLDER = re.compile(r'<a href="/browse/[^"]+/"[^>]*><strong>(.*?)/</strong></a>\s*<span>(.*?)</span>(.*?)</div>', re.S)
_MAGNET = re.compile(r'data-magnet="magnet:\?xt=urn:btih:([0-9a-fA-F]{40})')
_RELEASE = re.compile(r'href="/assets/(Minerva_Myrient_[^/"]+)/[^"]*\.torrent"')


def http(base_url: str) -> httpx.Client:
    """The HTTP client every call goes through; tests swap in a fake one."""
    return httpx.Client(base_url=base_url, headers={"User-Agent": USER_AGENT}, timeout=60, follow_redirects=True)


@dataclass(frozen=True)
class Folder:
    """A folder of a collection, with its torrent's info hash."""

    group: str
    name: str
    info_hash: str


class Minerva:
    def __init__(self, site: str = SITE):
        self.site = (site or SITE).rstrip("/")
        self.client = http(self.site)

    def __enter__(self) -> Minerva:
        return self

    def __exit__(self, *_: Any) -> None:
        self.client.close()

    def folders(self, group: str) -> list[Folder]:
        """The folders of a collection, such as No-Intro, that have a torrent of their own."""
        response = self.client.get(f"/browse/{quote(group)}/")
        if response.status_code == 404:
            raise LookupError(f"Minerva has no collection called {group}.")
        response.raise_for_status()
        found = []
        for match in _FOLDER.finditer(response.text):
            # A folder split into several torrents, such as IBM - PC compatible's, has a list of magnets instead.
            if magnet := _MAGNET.search(match[3]):
                found.append(Folder(group, html.unescape(match[1]), magnet[1].lower()))
        if not found:
            raise RuntimeError(f"Minerva's {group} page lists no folders; the site may have changed.")
        return found

    def release(self) -> str:
        """Where the current release's .torrent files are, such as Minerva_Myrient_v0.3, read from a game's page."""
        response = self.client.get("/v1/api/rom/search", params={"query": "usa", "offset": 0})
        response.raise_for_status()
        for game in response.json()[:5]:
            page = self.client.get("/rom", params={"id": game["id"]})
            if page.is_success and (found := _RELEASE.search(page.text)):
                return found[1]
        raise RuntimeError("Couldn't find where Minerva's .torrent files are; fill in Torrents address.")

    def torrent(self, base: str, folder: Folder) -> bytes:
        """The folder's .torrent file. `base` is the address the release's files are at."""
        url = f"{base.rstrip('/')}/{quote(f'Minerva_Myrient - {folder.group} - {folder.name}.torrent')}"
        response = self.client.get(url)
        if response.status_code == 404:
            raise LookupError(f"Minerva has no .torrent file for {folder.group} - {folder.name} at {base}.")
        response.raise_for_status()
        if not response.content.startswith(b"d"):
            raise RuntimeError(f"Minerva's .torrent file for {folder.group} - {folder.name} isn't one.")
        return response.content

    def search(self, query: str, group: str) -> list[dict[str, Any]]:
        """Minerva's own search of a collection's files by name: each with its id, full_path, magnet and so_id."""
        response = self.client.get("/v1/api/rom/search", params={"query": query.lower(), "group": group, "offset": 0})
        if response.status_code in (429, 503):
            raise RuntimeError("Minerva is busy; try again in a few seconds.")
        response.raise_for_status()
        return response.json()


def torrents_base(settings: dict[str, Any], release: str | None) -> str:
    """Where the .torrent files are: the setting, or the release read from the site."""
    if url := str(settings.get("torrentsUrl") or "").strip():
        return url
    if not release:
        raise RuntimeError("Couldn't find where Minerva's .torrent files are; fill in Torrents address.")
    return f"{site(settings)}/assets/{release}"


def site(settings: dict[str, Any]) -> str:
    return str(settings.get("siteUrl") or SITE).rstrip("/")
