"""What this plugin keeps of Minerva's: each collection's folders, and the .torrent files of the folders searched.

Both are kept in the cache volume, so a restart doesn't read them again. The folder lists are read again every
`refreshHours`, which is how a new torrent for a folder is noticed: its info hash changes, and its .torrent file is
fetched again the next time it's searched. A .torrent file is kept under its info hash, so it never goes stale.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

import romdex_retriever_qbit as qbit

from .minerva import Folder, Minerva, site, torrents_base

log = logging.getLogger("minerva")

GROUPS = ["No-Intro", "Redump"]
_PARSED = 24  # folders' file lists kept in memory, the latest searched
_FOLDERS_IN_ONE_SEARCH = 6


def groups(settings: dict[str, Any]) -> list[str]:
    """The collections to look in, in order, from the setting."""
    return [g.strip() for g in re.split(r"[,\n]", str(settings.get("groups") or ", ".join(GROUPS))) if g.strip()]


@dataclass
class Sets:
    """The folders of the collections, as last read, and where their .torrent files are."""

    folders: list[Folder]
    release: str | None
    read_at: float
    problems: list[str] = field(default_factory=list)


@dataclass
class FolderFiles:
    """A folder's torrent: its info hash, its files, and its files by their names without .zip, in lowercase."""

    info_hash: str
    files: list[qbit.TorrentFile]
    by_stem: dict[str, list[qbit.TorrentFile]]


def stem(path: str) -> str:
    """A file's name without its folder and its archive's extension: the dump's name, as Minerva names its zips."""
    name = PurePosixPath(path).name
    return name[:-len(suffix)] if (suffix := PurePosixPath(name).suffix.lower()) in (".zip", ".7z") else name


class Index:
    def __init__(self, cache: Path):
        self.cache = cache
        self._lock = threading.Lock()
        self._folder_locks: dict[str, threading.Lock] = {}
        self._sets: dict[str, Sets] = {}  # by the settings' site and collections
        self._parsed: OrderedDict[str, FolderFiles] = OrderedDict()

    # ---- The folders ----

    def sets(self, settings: dict[str, Any], force: bool = False) -> Sets:
        """The folders of the collections the settings name, read again when they're older than refreshHours."""
        key = json.dumps([site(settings), groups(settings)])
        with self._lock:
            current = self._sets.get(key) or self._load_sets(key)
            hours = float(settings.get("refreshHours", 24) or 0)
            stale = current is None or force or (hours > 0 and time.time() - current.read_at > hours * 3600)
            if not stale:
                return current
            try:
                fresh = self._read_sets(settings)
            except Exception as e:
                if current is None:
                    raise
                # Minerva can't be reached: the lists from before do, and they're tried again next time.
                log.warning("Couldn't read Minerva's folders again, using those from before: %s", e)
                return current
            self._sets[key] = fresh
            self._save_sets(key, fresh)
            self._forget_torrents(fresh)
            return fresh

    def _read_sets(self, settings: dict[str, Any]) -> Sets:
        folders, problems = [], []
        with Minerva(site(settings)) as minerva:
            for group in groups(settings):
                try:
                    folders += minerva.folders(group)
                except Exception as e:
                    problems.append(f"couldn't read {group}: {e}")
            if not folders:
                raise RuntimeError("; ".join(problems) or "Minerva lists no folders.")
            release = None
            if not str(settings.get("torrentsUrl") or "").strip():
                try:
                    release = minerva.release()
                except Exception as e:
                    problems.append(str(e).rstrip("."))
        return Sets(folders, release, time.time(), problems)

    def _sets_file(self) -> Path:
        return self.cache / "folders.json"

    def _load_sets(self, key: str) -> Sets | None:
        try:
            stored = json.loads(self._sets_file().read_text()).get(key)
        except (OSError, ValueError):
            return None
        if not stored:
            return None
        found = Sets([Folder(*f) for f in stored["folders"]], stored.get("release"), stored["read_at"], stored.get("problems", []))
        self._sets[key] = found
        return found

    def _save_sets(self, key: str, sets: Sets) -> None:
        try:
            stored = json.loads(self._sets_file().read_text())
        except (OSError, ValueError):
            stored = {}
        stored[key] = {"folders": [[f.group, f.name, f.info_hash] for f in sets.folders], "release": sets.release,
                       "read_at": sets.read_at, "problems": sets.problems}
        self.cache.mkdir(parents=True, exist_ok=True)
        temporary = self._sets_file().with_suffix(".tmp")
        temporary.write_text(json.dumps(stored))
        temporary.replace(self._sets_file())

    # ---- A folder's torrent ----

    def _torrent_file(self, info_hash: str) -> Path:
        return self.cache / "torrents" / f"{info_hash}.torrent"

    def torrent(self, settings: dict[str, Any], sets: Sets, folder: Folder) -> bytes:
        """The folder's .torrent file, from the cache or from Minerva."""
        cached = self._torrent_file(folder.info_hash)
        with self._folder_lock(folder.info_hash):
            if cached.is_file():
                return cached.read_bytes()
            with Minerva(site(settings)) as minerva:
                data = minerva.torrent(torrents_base(settings, sets.release), folder)
            info_hash, _ = qbit.read(data)
            if info_hash != folder.info_hash:
                # Minerva's page and its file disagree, as for a moment while a release changes: the file is what
                # qBittorrent gets, so it's what's kept, under the hash the page gave, until the page changes too.
                log.warning("%s - %s: the page says %s, the .torrent file is %s", folder.group, folder.name,
                            folder.info_hash, info_hash)
            cached.parent.mkdir(parents=True, exist_ok=True)
            temporary = cached.with_suffix(".tmp")
            temporary.write_bytes(data)
            temporary.replace(cached)
            return data

    def files(self, settings: dict[str, Any], sets: Sets, folder: Folder) -> FolderFiles:
        """The folder's torrent's files, read from its .torrent file once and kept."""
        with self._lock:
            if (found := self._parsed.get(folder.info_hash)) is not None:
                self._parsed.move_to_end(folder.info_hash)
                return found
        info_hash, files = qbit.read(self.torrent(settings, sets, folder))
        by_stem: dict[str, list[qbit.TorrentFile]] = {}
        for f in files:
            by_stem.setdefault(stem(f.path).lower(), []).append(f)
        found = FolderFiles(info_hash, files, by_stem)
        with self._lock:
            self._parsed[folder.info_hash] = found
            while len(self._parsed) > _PARSED:
                self._parsed.popitem(last=False)
        return found

    def _folder_lock(self, key: str) -> threading.Lock:
        with self._lock:
            return self._folder_locks.setdefault(key, threading.Lock())

    def _forget_torrents(self, sets: Sets) -> None:
        """Deletes the .torrent files of torrents no folder has any more."""
        current = {f.info_hash for s in self._sets.values() for f in s.folders} | {f.info_hash for f in sets.folders}
        for cached in (self.cache / "torrents").glob("*.torrent"):
            if cached.stem not in current:
                cached.unlink(missing_ok=True)
                self._parsed.pop(cached.stem, None)


# ---- Which folders a system's games are in ----

_BRACKETS = re.compile(r"\s*[(\[][^)\]]*[)\]]")


def _bare(name: str) -> str:
    """A name without what's in brackets, in lowercase: `Nintendo - Nintendo DS (Decrypted)` is `nintendo - nintendo ds`."""
    return re.sub(r"\s+", " ", _BRACKETS.sub("", name)).strip().lower()


def folders_for(system: str, folders: list[Folder], order: list[str]) -> list[Folder]:
    """The folders a system's games are in. A folder named as the system's DAT is all there is when there's one;
    otherwise those named for it with something more, such as `(Decrypted)`, or ` - NKit RVZ`, the plainest first. A
    system named without its maker, such as `PlayStation 2`, is looked for after the maker's name."""
    rank = {g.lower(): i for i, g in enumerate(order)}

    def by_group(f: Folder) -> tuple[int, bool, int, int, str]:
        # Folders of BIOS images hold no games, so they're looked in last.
        return (rank.get(f.group.lower(), len(rank)), "bios" in f.name.lower(), f.name.count("("), len(f.name), f.name)

    wanted = system.strip().lower()
    if exact := [f for f in folders if f.name.lower() == wanted]:
        return sorted(exact, key=by_group)
    bare = _bare(system)
    if not bare:
        return []

    def related(f: Folder) -> bool:
        name = _bare(f.name)
        if name == bare or name.startswith(bare + " - "):
            return True
        # Without its maker: PlayStation 2 is Sony - PlayStation 2's.
        return " - " not in bare and name.split(" - ", 1)[-1] == bare

    return sorted((f for f in folders if related(f)), key=by_group)[:_FOLDERS_IN_ONE_SEARCH]
