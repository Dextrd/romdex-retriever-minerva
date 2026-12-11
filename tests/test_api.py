"""The Minerva retriever against a fake Minerva and a fake qBittorrent, as Romdex calls it."""

from __future__ import annotations

import hashlib
import re
import time
from pathlib import Path
from urllib.parse import parse_qs, unquote

import httpx
import pytest
from fastapi.testclient import TestClient
from romdex_retriever_qbit import fetch as fetching
from romdex_retriever_qbit import qbittorrent, torrent

from app import index as indexing
from app import main, minerva, retrieve
from app.minerva import Folder


def bencode(value) -> bytes:
    if isinstance(value, int):
        return b"i%de" % value
    if isinstance(value, str):
        value = value.encode()
    if isinstance(value, bytes):
        return b"%d:%s" % (len(value), value)
    if isinstance(value, list):
        return b"l" + b"".join(bencode(v) for v in value) + b"e"
    return b"d" + b"".join(bencode(k) + bencode(value[k]) for k in sorted(value)) + b"e"


def make_torrent(group: str, folder: str, files: list[tuple[str, int]]) -> tuple[bytes, str]:
    """A torrent as Minerva makes them: everything under Minerva_Myrient/<collection>/<folder>/."""
    info = {"name": "Minerva_Myrient", "piece length": 16384, "pieces": b"\0" * 20,
            "files": [{"path": [group, folder, name], "length": size} for name, size in files]}
    return bencode({"announce": "udp://tracker.invalid/announce", "info": info}), hashlib.sha1(bencode(info)).hexdigest()


# Made-up games, as Romdex's fixtures are.
HANDHELD = [("Frog Racer (Europe).zip", 30000), ("Pixel Pond (Japan).zip", 20000), ("Pixel Pond (USA).zip", 20001),
            ("Zap Lily (USA).zip", 9000)]
HANDHELD_TORRENT, HANDHELD_HASH = make_torrent("No-Intro", "Made-up - Handheld", HANDHELD)
HANDHELD_PRIVATE_TORRENT, HANDHELD_PRIVATE_HASH = make_torrent("No-Intro", "Made-up - Handheld (Private)",
                                                               [("Pixel Pond (USA) (Beta).zip", 100)])
DISC = [("Lily Leap (Europe).zip", 900000), ("Lily Leap (USA).zip", 900001)]
DISC_TORRENT, DISC_HASH = make_torrent("Redump", "Made-up - Disc", DISC)
OTHER_TORRENT, OTHER_HASH = make_torrent("Redump", "Made-up Corp - Odd Console - Special", [("Moth Moth (Japan).zip", 500)])

TORRENTS = {
    ("No-Intro", "Made-up - Handheld"): (HANDHELD_TORRENT, HANDHELD_HASH),
    ("No-Intro", "Made-up - Handheld (Private)"): (HANDHELD_PRIVATE_TORRENT, HANDHELD_PRIVATE_HASH),
    ("Redump", "Made-up - Disc"): (DISC_TORRENT, DISC_HASH),
    ("Redump", "Made-up Corp - Odd Console - Special"): (OTHER_TORRENT, OTHER_HASH),
}

POND_GAME = {"system": "Made-up - Handheld", "title": "Pixel Pond", "dumps": [
    {"name": "Pixel Pond (USA)", "regions": ["USA"], "files": [{"name": "Pixel Pond (USA).gb", "size": 32768, "crc32": "1234abcd"}]},
    {"name": "Pixel Pond (Japan)", "regions": ["Japan"], "files": [{"name": "Pixel Pond (Japan).gb", "size": 32768}]},
]}
LEAP_GAME = {"system": "Made-up - Disc", "title": "Lily Leap", "dumps": [
    {"name": "Lily Leap (USA)", "regions": ["USA"], "files": [{"name": "Lily Leap (USA).cue", "size": 300}]}]}


def browse_page(group: str, folders: list[tuple[str, str]]) -> str:
    rows = "".join(f'''
        <div class="entry" data-name="{name.lower()}">
            <a href="/browse/{group}/{name}/" draggable="false"><strong>{name.replace("&", "&amp;")}/</strong></a>
            <span>1.00 MB</span>
            <span style="text-align: right;">
                <a href="/assets/dats/{group}/{name}.dat" download title="Download DAT File">🗂</a>
                <a href="javascript:void(0)" class="magnet-link-btn" data-magnet="magnet:?xt=urn:btih:{info_hash}&amp;dn=Minerva_Myrient" title="Download Magnet">🧲</a>
            </span>
        </div>''' for name, info_hash in folders)
    return f"<html><body><div class='dir'>{rows}</div></body></html>"


class FakeMinerva:
    def __init__(self):
        self.torrents = dict(TORRENTS)
        self.release = "Minerva_Myrient_v0.3"
        self.requests: list[str] = []
        self.down = False
        self.searches: dict[str, list[dict]] = {}

    def folders(self, group: str) -> list[tuple[str, str]]:
        return [(name, info_hash) for (g, name), (_, info_hash) in self.torrents.items() if g == group]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = unquote(request.url.path)
        self.requests.append(path)
        if self.down:
            return httpx.Response(503)
        if m := re.fullmatch(r"/browse/([^/]+)/", path):
            folders = self.folders(m[1])
            if not folders:
                return httpx.Response(404)
            # A folder split into several torrents has a list of magnets, not one.
            extra = '<div class="entry"><a href="/browse/Redump/Split/" draggable="false"><strong>Split/</strong></a> <span>1 TB</span><span><a class="magnet-link-btn" data-magnets="[&quot;magnet:?xt=urn:btih:aa&quot;]">🧲</a></span></div>'
            return httpx.Response(200, text=browse_page(m[1], folders).replace("</div></body>", extra + "</div></body>"))
        if path == "/v1/api/rom/search":
            query = request.url.params.get("query")
            if "group" in request.url.params:
                return httpx.Response(200, json=self.searches.get(f"{request.url.params['group']}:{query}", []))
            return httpx.Response(200, json=[{"id": 7, "full_path": "./No-Intro/Made-up - Handheld/Frog Racer (Europe).zip",
                                              "magnet": "magnet:?xt=urn:btih:x", "so_id": 0}])
        if path == "/rom":
            return httpx.Response(200, text=f'<a href="/assets/{self.release}/Minerva_Myrient - No-Intro - Made-up - Handheld.torrent">.torrent</a>')
        if m := re.fullmatch(r"/assets/([^/]+)/Minerva_Myrient - (No-Intro|Redump) - (.+)\.torrent", path):
            found = self.torrents.get((m[2], m[3]))
            if m[1] != self.release or not found:
                return httpx.Response(404, text="<html>Not found</html>")
            return httpx.Response(200, content=found[0])
        return httpx.Response(404)


class FakeQBittorrent:
    """qBittorrent with torrents that finish downloading as soon as they're started."""

    def __init__(self, folder: Path, torrents: list[bytes]):
        self.folder, self.known, self.added, self.deleted, self.priorities = folder, torrents, {}, [], {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v2")
        form = parse_qs(request.content.decode(errors="replace")) if request.method == "POST" and b"Content-Disposition" not in request.content else {}
        if path == "/app/version":
            return httpx.Response(200, text="v5.1.4")
        if path == "/app/defaultSavePath":
            return httpx.Response(200, text="/downloads")
        if path == "/torrents/add":
            data = next(t for t in self.known if t in request.content)
            info_hash, files = torrent.read(data)
            self.added[info_hash] = {"files": files, "started": False, "body": request.content, "tags": {"romdex"}}
            return httpx.Response(200, text="Ok.")
        if path in ("/torrents/addTags", "/torrents/removeTags", "/torrents/deleteTags"):
            return httpx.Response(200)
        if path == "/torrents/tags":
            return httpx.Response(200, json=["romdex"])
        if path == "/torrents/info" and "hashes" not in request.url.params:
            return httpx.Response(200, json=[{"hash": h, "tags": "romdex"} for h in self.added])
        if path == "/torrents/info":
            h = request.url.params["hashes"]
            t = self.added.get(h)
            return httpx.Response(200, json=[{"hash": h, "name": "Minerva_Myrient", "state": "uploading" if t["started"] else "stoppedDL",
                                              "save_path": "/downloads/romdex", "tags": "romdex"}] if t else [])
        if path == "/torrents/files":
            t = self.added.get(request.url.params["hash"])
            if not t:
                return httpx.Response(404)
            prio = self.priorities.get(request.url.params["hash"], {})
            return httpx.Response(200, json=[{"index": f.index, "name": f.path, "size": f.size, "priority": prio.get(f.index, 1),
                                              "progress": 1 if t["started"] and prio.get(f.index, 1) else 0} for f in t["files"]])
        if path == "/torrents/filePrio":
            for i in form["id"][0].split("|"):
                self.priorities.setdefault(form["hash"][0], {})[int(i)] = int(form["priority"][0])
            return httpx.Response(200)
        if path == "/torrents/start":
            t = self.added[form["hashes"][0]]
            t["started"] = True
            for f in t["files"]:
                if self.priorities.get(form["hashes"][0], {}).get(f.index, 1):
                    (self.folder / f.path).parent.mkdir(parents=True, exist_ok=True)
                    (self.folder / f.path).write_bytes(b"zip " + f.path.encode())
            return httpx.Response(200)
        if path == "/torrents/delete":
            self.deleted.append(form["hashes"][0])
            return httpx.Response(200)
        return httpx.Response(404)


@pytest.fixture
def fakes(monkeypatch, tmp_path):
    (tmp_path / "staging").mkdir()
    site = FakeMinerva()
    qb = FakeQBittorrent(tmp_path / "downloads", [t for t, _ in TORRENTS.values()])
    monkeypatch.setattr(minerva, "http", lambda base_url: httpx.Client(base_url=base_url, transport=httpx.MockTransport(site)))
    monkeypatch.setattr(qbittorrent, "http", lambda base_url, headers: httpx.Client(
        base_url=base_url, headers=headers, transport=httpx.MockTransport(qb)))
    monkeypatch.setattr(main.retriever, "staging_root", tmp_path / "staging")
    monkeypatch.setattr(main, "index", indexing.Index(tmp_path / "cache"))
    monkeypatch.setattr(fetching, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(fetching, "_tidied", set())
    settings = {"qbittorrentUrl": "http://qbittorrent:8080", "downloadsFolder": str(tmp_path / "downloads")}
    return TestClient(main.app), site, qb, settings


def search(client, settings, target, **extra):
    response = client.post("/v1/search", json={"settings": settings, "target": target, **extra})
    assert response.status_code == 200, response.json()
    return response.json()["candidates"]


def fetch(client, settings, target, candidate, job):
    started = client.post("/v1/fetch", json={"settings": settings, "jobId": job, "target": target, "candidate": candidate,
                                             "stagingDirectory": job})
    assert started.status_code == 202, started.json()
    for _ in range(300):
        status = client.get(f"/v1/fetch/{job}").json()
        if status["state"] not in ("queued", "running"):
            return status
        time.sleep(0.01)
    raise TimeoutError(status)


def torrent_requests(site: FakeMinerva) -> list[str]:
    return [r for r in site.requests if r.endswith(".torrent")]


def test_manifest():
    manifest = TestClient(main.app).get("/v1/manifest").json()
    assert manifest["contractVersion"] == "1.2"
    assert manifest["capabilities"] == ["search", "cancel"]
    assert [c["id"] for c in manifest["checks"]] == ["reflinks", "refresh"]
    properties = manifest["settingsSchema"]["properties"]
    assert properties["groups"]["default"] == "No-Intro, Redump"
    assert [k for k, v in properties.items() if v.get("writeOnly")] == ["qbittorrentPassword"]


def test_a_game_is_offered_by_its_dumps_names_the_preferred_first(fakes):
    client, site, _, settings = fakes
    candidates = search(client, settings, POND_GAME)
    assert [c["dumpName"] for c in candidates] == ["Pixel Pond (USA)", "Pixel Pond (Japan)"]
    first = candidates[0]
    assert first["name"] == "Pixel Pond (USA)"
    assert first["source"] == "Minerva (No-Intro)"
    assert first["score"] == 1.0 and first["format"] == "zip" and first["size"] == 20001
    assert first["url"] == "https://minerva-archive.org/browse/No-Intro/Made-up%20-%20Handheld/"
    assert "verified" not in first  # Minerva gives no checksums: Romdex checks what arrives
    # Only the folder named as the system's DAT is read, not the Private one beside it.
    assert torrent_requests(site) == ["/assets/Minerva_Myrient_v0.3/Minerva_Myrient - No-Intro - Made-up - Handheld.torrent"]


def test_the_dump_asked_for_is_the_one_offered(fakes):
    client, _, _, settings = fakes
    candidates = search(client, settings, {**POND_GAME, "dumpName": "Pixel Pond (Japan)"})
    assert [c["dumpName"] for c in candidates] == ["Pixel Pond (Japan)"]
    assert search(client, settings, {**POND_GAME, "dumpName": "Pixel Pond (Brazil)"}) == []


def test_torrents_and_folder_lists_are_kept_between_searches_and_restarts(fakes, tmp_path, monkeypatch):
    client, site, _, settings = fakes
    search(client, settings, POND_GAME)
    search(client, settings, POND_GAME)
    assert len(torrent_requests(site)) == 1
    assert len([r for r in site.requests if r.startswith("/browse/")]) == 2  # No-Intro and Redump, once

    monkeypatch.setattr(main, "index", indexing.Index(tmp_path / "cache"))  # as after a restart
    site.requests.clear()
    assert search(client, settings, POND_GAME)
    assert site.requests == []


def test_a_folders_new_torrent_is_noticed_and_the_old_one_forgotten(fakes, tmp_path):
    client, site, _, settings = fakes
    search(client, settings, POND_GAME)
    newer, newer_hash = make_torrent("No-Intro", "Made-up - Handheld", HANDHELD + [("Pixel Pond (USA) (Rev 1).zip", 20002)])
    site.torrents[("No-Intro", "Made-up - Handheld")] = (newer, newer_hash)
    target = {**POND_GAME, "dumps": [{"name": "Pixel Pond (USA) (Rev 1)", "regions": ["USA"], "files": []}]}

    assert search(client, settings, target) == []  # the folder list is a day old at most
    client.post("/v1/checks/refresh", json={"settings": settings})
    [candidate] = search(client, settings, target)
    assert newer_hash in candidate["candidateId"]
    assert sorted(p.stem for p in (tmp_path / "cache" / "torrents").iterdir()) == [newer_hash]


def test_a_system_is_found_in_a_folder_named_for_it_with_more(fakes):
    client, site, _, settings = fakes
    target = {**LEAP_GAME, "system": "Made-up - Disc (Some DAT's own name)"}
    assert [c["dumpName"] for c in search(client, settings, target)] == ["Lily Leap (USA)"]
    assert [c["source"] for c in search(client, settings, {**LEAP_GAME, "system": "Disc"})] == ["Minerva (Redump)"]


def test_folders_for_a_system():
    folders = [Folder("No-Intro", "Nintendo - Nintendo DS (Decrypted)", "1"), Folder("No-Intro", "Nintendo - Nintendo DS (Decrypted) (Private)", "2"),
               Folder("No-Intro", "Nintendo - Nintendo DSi (Decrypted)", "3"), Folder("Redump", "Nintendo - GameCube - BIOS Images", "9"), Folder("Redump", "Nintendo - GameCube - NKit RVZ [zstd-19-128k]", "4"),
               Folder("No-Intro", "Nintendo - Game Boy", "5"), Folder("No-Intro", "Nintendo - Game Boy Color", "6"),
               Folder("Redump", "Sony - PlayStation 2", "7"), Folder("No-Intro", "Sony - PlayStation 2 (Misc)", "8")]
    order = ["No-Intro", "Redump"]
    names = lambda system: [f.info_hash for f in indexing.folders_for(system, folders, order)]
    assert names("Nintendo - Game Boy") == ["5"]  # exactly: not Game Boy Color
    assert names("nintendo - game boy") == ["5"]
    assert names("Nintendo - Nintendo DS") == ["1", "2"]  # the plainest first; not DSi
    assert names("Nintendo - GameCube") == ["4", "9"]  # the games before the BIOS images
    assert names("Sony - PlayStation 2") == ["7"]
    assert names("PlayStation 2") == ["8", "7"]  # No-Intro first, as the collections are ordered
    assert names("Nintendo - Virtual Boy") == []


def test_a_system_no_folder_is_named_for_is_found_by_minervas_search(fakes):
    client, site, _, settings = fakes
    site.searches["Redump:moth moth"] = [
        {"id": 1, "full_path": "./Redump/Made-up Corp - Odd Console - Special/Moth Moth (Japan).zip", "magnet": "m", "so_id": 0},
        {"id": 2, "full_path": "./Redump/Split/M/Moth Moth (Japan).zip", "magnet": "m", "so_id": 0}]
    target = {"system": "Odd Corp - The Odd Console", "title": "Moth Moth", "dumps": [
        {"name": "Moth Moth (Japan)", "regions": ["Japan"], "files": []}]}
    [candidate] = search(client, settings, target)
    assert candidate["source"] == "Minerva (Redump)" and candidate["dumpName"] == "Moth Moth (Japan)"


def test_a_game_no_verifier_lists_is_found_by_its_name(fakes):
    client, _, _, settings = fakes
    target = {"system": "Made-up - Handheld", "title": "Pixel Pond", "dumps": [],
              "game": {"name": "Pixel Pond", "otherNames": ["Pikuseru Ike"], "ids": {}}}
    candidates = search(client, settings, target)
    assert sorted(c["name"] for c in candidates) == ["Pixel Pond (Japan)", "Pixel Pond (USA)"]
    assert all(c["score"] == 0.8 and "dumpName" not in c for c in candidates)
    assert search(client, settings, {**target, "verifiedOnly": True}) == []


def test_updates_and_dlc_are_not_offered(fakes):
    client, site, _, settings = fakes
    target = {**POND_GAME, "addOn": {"kind": "Update", "game": "Pixel Pond", "version": "v1", "titleIds": ["0100"], "files": []}}
    assert search(client, settings, target) == []
    assert site.requests == []


def test_the_torrents_address_is_read_from_the_site_or_the_setting(fakes):
    client, site, _, settings = fakes
    site.release = "Minerva_Myrient_v0.4"
    assert search(client, settings, POND_GAME)
    assert torrent_requests(site)[0].startswith("/assets/Minerva_Myrient_v0.4/")

    site.requests.clear()
    settings = {**settings, "torrentsUrl": "https://minerva-archive.org/assets/Minerva_Myrient_v0.4/", "groups": "Redump"}
    assert search(client, settings, LEAP_GAME)
    assert "/rom" not in site.requests
    assert torrent_requests(site) == ["/assets/Minerva_Myrient_v0.4/Minerva_Myrient - Redump - Made-up - Disc.torrent"]


def test_when_minerva_is_down_what_was_read_before_is_used(fakes):
    client, site, _, settings = fakes
    search(client, settings, POND_GAME)
    site.down = True
    assert client.post("/v1/checks/refresh", json={"settings": settings}).json() == {
        "passed": True, "message": "Read 4 folders in No-Intro, Redump; their torrents are at "
                                   "https://minerva-archive.org/assets/Minerva_Myrient_v0.3."}
    assert [c["dumpName"] for c in search(client, settings, POND_GAME)][0] == "Pixel Pond (USA)"


def test_minerva_down_from_the_start(fakes):
    client, site, _, settings = fakes
    site.down = True
    response = client.post("/v1/search", json={"settings": settings, "target": POND_GAME})
    assert response.status_code == 502 and response.json()["code"] == "source-unavailable"
    health = client.post("/v1/health", json={"settings": settings}).json()
    assert health["status"] == "unhealthy" and health["message"].startswith("Couldn't reach Minerva")


def test_a_game_is_downloaded_with_just_its_file(fakes, tmp_path):
    client, site, qb, settings = fakes
    candidate = search(client, settings, POND_GAME)[0]
    status = fetch(client, settings, POND_GAME, candidate, "job-1")

    assert status["state"] == "completed", status
    assert [f["path"] for f in status["files"]] == ["Pixel Pond (USA).zip"]
    assert qb.priorities[HANDHELD_HASH] == {0: 0, 1: 0, 3: 0}
    assert (tmp_path / "staging" / "job-1" / "Pixel Pond (USA).zip").read_bytes().endswith(b"Made-up - Handheld/Pixel Pond (USA).zip")
    assert len(torrent_requests(site)) == 1  # the .torrent file searching kept


def test_a_torrent_that_numbers_its_files_otherwise_is_picked_by_name():
    picked = {"g": "No-Intro", "n": "Made-up - Handheld", "f": [[2, "Pixel Pond (USA).zip"]], "d": "Pixel Pond (USA)"}
    _, files = torrent.read(make_torrent("No-Intro", "Made-up - Handheld", [("A.zip", 1)] + HANDHELD)[0])
    assert retrieve.pick(picked, files) == ("Pixel Pond (USA)", [3])
    with pytest.raises(RuntimeError, match="doesn't have Gone.zip any more"):
        retrieve.pick({**picked, "f": [[9, "Gone.zip"]]}, files)


def test_a_candidate_from_elsewhere_is_refused(fakes):
    client, _, _, settings = fakes
    response = client.post("/v1/fetch", json={"settings": settings, "jobId": "j", "target": POND_GAME, "stagingDirectory": "j",
                                              "candidate": {"candidateId": "{\"h\": \"x\"}", "name": "x", "source": "x"}})
    assert response.status_code == 400 and response.json()["code"] == "invalid-candidate"


def test_health(fakes, tmp_path):
    client, _, _, settings = fakes
    (tmp_path / "downloads" / "romdex").mkdir(parents=True)
    health = client.post("/v1/health", json={"settings": {**settings, "downloadsFolder": str(tmp_path / "downloads" / "romdex")}}).json()
    assert health == {"status": "healthy", "message": "Minerva has 4 folders in No-Intro, Redump, qBittorrent v5.1.4"}


def test_a_collection_minerva_has_not_is_a_problem_not_a_failure(fakes):
    client, _, _, settings = fakes
    result = client.post("/v1/checks/refresh", json={"settings": {**settings, "groups": "No-Intro, Nope"}}).json()
    assert result["passed"] is False
    assert "couldn't read Nope: Minerva has no collection called Nope." in result["message"]


def test_settings_that_will_not_do(fakes):
    client, _, _, settings = fakes
    for bad, problem in (({"groups": " , "}, "Collections"), ({"refreshHours": -1}, "whole number"), ({"qbittorrentUrl": ""}, "qBittorrent")):
        response = client.post("/v1/search", json={"settings": {**settings, **bad}, "target": POND_GAME})
        assert response.status_code == 400 and problem in response.json()["error"]
