"""Finding a game's dumps in Minerva's torrents, and fetching just their files with qBittorrent.

Minerva's torrents hold one zip for each dump, named as its DAT names it, such as `Pixel Pond (USA).zip`, so a dump is
found by its name in the file list of its system's torrent, read from the torrent's .torrent file. A game no verifier
lists is found by its name without what's in brackets. Romdex works out what arrived from its checksums either way.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote

import romdex_retriever_qbit as qbit
from romdex_retriever import Candidate, Job, Target, TargetDump

from .index import Index, Sets, _bare, folders_for, groups, stem
from .minerva import Folder, Minerva, site

log = logging.getLogger("minerva")

EXACT, BY_TITLE = 1.0, 0.8


def dumps(target: Target) -> list[TargetDump]:
    """The dumps wanted: the one asked for, or any, the preferred first."""
    return [d for d in target.dumps if not target.dump_name or d.name == target.dump_name]


def titles(target: Target) -> set[str]:
    """What the game is called, without what's in brackets, for a game no verifier lists."""
    names = {target.title, *(([target.game.name] + target.game.other_names) if target.game else [])}
    return {_bare(n) for n in names if _bare(n)}


def search(index: Index, target: Target, limit: int, settings: dict[str, Any]) -> list[Candidate]:
    if target.add_on is not None:
        return []  # Minerva's No-Intro and Redump sets hold games, not their updates or DLC
    wanted = dumps(target)
    if not wanted and (target.verified_only or target.dumps):
        return []
    sets = index.sets(settings)
    order = groups(settings)
    folders = folders_for(target.system, sets.folders, order)
    if not folders:
        folders = _found_by_minerva(sets, target, wanted, settings)
    log.info("%s on %s: looking in %s", target.title, target.system,
             ", ".join(f"{f.group} - {f.name}" for f in folders) or "nothing")

    found: list[tuple[tuple[int, int], Candidate]] = []
    by_name = {d.name.lower(): (i, d) for i, d in enumerate(wanted)}
    for g, folder in enumerate(folders):
        try:
            files = index.files(settings, sets, folder)
        except Exception as e:
            log.warning("Couldn't read %s - %s's torrent: %s", folder.group, folder.name, e)
            continue
        if wanted:
            for name, (rank, dump) in by_name.items():
                for f in files.by_stem.get(name, [])[:1]:
                    found.append(((rank, g), _candidate(settings, folder, files.info_hash, f, dump.name, EXACT)))
        else:
            game = titles(target)
            for name, matching in files.by_stem.items():
                if _bare(name) in game:
                    f = matching[0]
                    found.append(((0, g), _candidate(settings, folder, files.info_hash, f, None, BY_TITLE)))
    found.sort(key=lambda c: c[0])
    return [c for _, c in found][:limit]


def _found_by_minerva(sets: Sets, target: Target, wanted: list[TargetDump], settings: dict[str, Any]) -> list[Folder]:
    """For a system no folder is named for, the folders Minerva's own search finds the game's dumps in."""
    names = {d.name.lower() for d in wanted}
    game = titles(target)
    known = {(f.group.lower(), f.name.lower()): f for f in sets.folders}
    found: list[Folder] = []
    with Minerva(site(settings)) as minerva:
        for group in groups(settings):
            try:
                results = minerva.search(target.title, group)
            except Exception as e:
                log.warning("Minerva's search of %s failed: %s", group, e)
                continue
            for result in results:
                # ./group/folder/file; a folder of several torrents, with a folder more, is left out.
                parts = PurePosixPath(str(result.get("full_path") or "").removeprefix("./")).parts
                if len(parts) != 3:
                    continue
                name = stem(parts[2]).lower()
                if (name in names) if names else (_bare(name) in game):
                    folder = known.get((parts[0].lower(), parts[1].lower()))
                    if folder and folder not in found:
                        found.append(folder)
    return found


def _candidate(settings: dict[str, Any], folder: Folder, info_hash: str, f: qbit.TorrentFile, dump_name: str | None,
               score: float) -> Candidate:
    name = PurePosixPath(f.path).name
    return Candidate(
        candidate_id=json.dumps({"g": folder.group, "n": folder.name, "h": folder.info_hash, "t": info_hash,
                                 "f": [[f.index, name]], "d": dump_name or stem(name)}),
        name=stem(name), source=f"Minerva ({folder.group})", dump_name=dump_name,
        url=f"{site(settings)}/browse/{quote(folder.group)}/{quote(folder.name)}/",
        format=PurePosixPath(name).suffix.lstrip(".").lower() or None, size=f.size, score=score,
        notes=f"From Minerva's {folder.group} torrent of {folder.name}, just {name}.")


def chosen(candidate_id: str) -> dict[str, Any]:
    """What a candidate ID says to fetch; refuses one this plugin didn't make."""
    try:
        found = json.loads(candidate_id)
        if not (found["g"] and found["n"] and found["h"] and found["t"] and found["f"]):
            raise ValueError
        return found
    except (ValueError, KeyError, TypeError):
        raise ValueError("That isn't one of this plugin's candidates.") from None


def fetch(index: Index, job: Job, candidate_id: str, directory: Path, settings: dict[str, Any]) -> list[dict[str, Any]]:
    """Downloads the dump's files from the folder's torrent with qBittorrent, into staging."""
    picked = chosen(candidate_id)
    folder = Folder(picked["g"], picked["n"], picked["h"])

    def source() -> bytes:
        # Only got when qBittorrent hasn't the torrent already; from the cache, as searching kept it.
        return index.torrent(settings, index.sets(settings), folder)

    return qbit.fetch_torrent(job, picked["t"], source, lambda files: pick(picked, files), directory, settings)


def pick(picked: dict[str, Any], files: list[qbit.TorrentFile]) -> tuple[str | None, list[int]]:
    """The files chosen when searching, by their numbers; by their names, should a new torrent have numbered them
    otherwise."""
    numbered = {f.index: f for f in files}
    by_name = {PurePosixPath(f.path).name: f.index for f in files}
    indexes = []
    for index, name in picked["f"]:
        if (f := numbered.get(index)) is not None and PurePosixPath(f.path).name == name:
            indexes.append(index)
        elif name in by_name:
            indexes.append(by_name[name])
        else:
            raise RuntimeError(f"Minerva's torrent of {picked['n']} doesn't have {name} any more.")
    return picked.get("d"), indexes
