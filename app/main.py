"""The Minerva retrieval plugin's HTTP API (Romdex retrieval contract v1.2)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import romdex_retriever_qbit as qbit
from romdex_retriever import Candidate, FetchRequest, Retriever, SearchRequest, Work, env, error

from . import retrieve
from .index import GROUPS, Index, groups
from .minerva import SITE, torrents_base

VERSION = "0.1.0"
CACHE = env("CACHE_ROOT", "/cache")

SETTINGS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "groups": {"type": "string", "default": ", ".join(GROUPS), "title": "Collections",
                   "description": "Minerva's collections to look in, in order, separated by commas: their names as "
                                  "Minerva's Browse page has them. A dump found in more than one comes from the first."},
        **qbit.SETTINGS,
        "refreshHours": {"type": "integer", "minimum": 0, "default": 24, "title": "Check for new torrents every (hours)",
                         "description": "How often the collections' lists of folders are read again, which is how a "
                                        "folder's new torrent is noticed. 0 reads them only on Refresh lists."},
        "torrentsUrl": {"type": "string", "default": "", "title": "Torrents address",
                        "description": "Where Minerva's .torrent files are, such as "
                                       "https://minerva-archive.org/assets/Minerva_Myrient_v0.3. Leave empty to read "
                                       "it from Minerva's site, which follows its new releases."},
        "siteUrl": {"type": "string", "default": SITE, "title": "Minerva address",
                    "description": "Change it only to use a mirror."},
    },
}

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
index = Index(Path(CACHE))

retriever = Retriever({
    "id": "romdex.retrieval.minerva",
    "name": "Minerva",
    "version": VERSION,
    "description": "Finds games in the MiNERVA Archive's No-Intro and Redump torrents by their DAT names, and downloads "
                   "just their files with your qBittorrent.",
    "homepage": "https://github.com/Dextrd/romdex-retriever-minerva",
    "settingsSchema": SETTINGS_SCHEMA,
    "access": {"network": ["minerva-archive.org", "your qBittorrent"],
               "files": ["staging (write)", "qBittorrent's downloads (read)", "cache (read and write)"]},
})
qbit.add_reflink_check(retriever)
app = retriever.app


def _plural(n: int, word: str) -> str:
    return f"{n:,} {word}{'' if n == 1 else 's'}"


@retriever.validate_settings
def check_settings(settings: dict[str, Any]) -> None:
    if not groups(settings):
        raise error(400, "Name at least one of Minerva's collections under Collections.", "invalid-settings")
    try:
        if int(settings.get("refreshHours", 24)) < 0:
            raise ValueError
    except (TypeError, ValueError):
        raise error(400, "Check for new torrents every (hours) must be a whole number, 0 or more.", "invalid-settings")
    qbit.validate(settings)


@retriever.check("refresh", "Refresh lists", "Reads the collections' lists of folders, and where their torrents are, "
                                              "from Minerva again now.")
def refresh(settings: dict[str, Any]) -> tuple[bool, str]:
    check_settings(settings)
    try:
        sets = index.sets(settings, force=True)
    except Exception as e:
        return False, f"Couldn't reach Minerva: {e}"
    message = f"Read {_plural(len(sets.folders), 'folder')} in {', '.join(groups(settings))}"
    if sets.problems:
        return False, f"{message}, but {'; and '.join(sets.problems)}."
    return True, f"{message}; their torrents are at {torrents_base(settings, sets.release)}."


@retriever.on_health
def health(settings: dict[str, Any]) -> dict[str, Any]:
    try:
        sets = index.sets(settings)
    except Exception as e:
        return {"status": "unhealthy", "message": f"Couldn't reach Minerva: {e}"}
    try:
        found = qbit.status(settings)
    except Exception as e:
        return {"status": "unhealthy", "message": f"Couldn't reach qBittorrent: {e}"}
    qbit.tidy(settings, retriever.jobs.running())
    message = f"Minerva has {_plural(len(sets.folders), 'folder')} in {', '.join(groups(settings))}, qBittorrent {found.version}"
    if problems := sets.problems + found.problems:
        return {"status": "degraded", "message": f"{message}, but {'; and '.join(problems)}."}
    return {"status": "healthy", "message": message}


@retriever.on_search
def search(request: SearchRequest) -> list[Candidate]:
    try:
        return retrieve.search(index, request.target, max(1, min(request.limit, 25)), request.settings)
    except Exception as e:
        raise error(502, f"Couldn't search Minerva: {e}", "source-unavailable")


@retriever.on_fetch
def fetch(request: FetchRequest, directory: Path) -> Work:
    try:
        retrieve.chosen(request.candidate.candidate_id)
    except ValueError as e:
        raise error(400, str(e), "invalid-candidate")
    # Clears up marks a restart left on qBittorrent's torrents, once after starting.
    qbit.tidy(request.settings, retriever.jobs.running() | {request.job_id})
    return lambda job: retrieve.fetch(index, job, request.candidate.candidate_id, directory, request.settings)
