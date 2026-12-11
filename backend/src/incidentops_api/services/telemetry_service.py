"""Normalization and fingerprinting of incoming telemetry events.

Stack frames arrive with the paths of the process that raised the error
(absolute, OS-specific, possibly inside a container). Code intelligence and the
knowledge graph identify files by repository-relative POSIX paths, so frames are
mapped onto that form here. Frames from libraries and the standard library are
dropped: they do not point at code the target repository owns.

The repository checkout is only read (``Path.is_file``), never written.
"""

import hashlib
from pathlib import Path
from typing import Any

# Path segments that mark third-party or interpreter code.
LIBRARY_MARKERS = ("site-packages", "dist-packages", ".venv", "venv")


def _to_posix(path: str) -> str:
    """Use forward slashes, so Windows paths compare like POSIX ones."""
    return path.replace("\\", "/")


def _is_library_path(posix_path: str) -> bool:
    """Whether the path is interpreter or third-party code: a pseudo-file such as
    ``<frozen runpy>``, or a path through a :data:`LIBRARY_MARKERS` directory.
    """
    if posix_path.startswith("<"):  # <frozen runpy>, <string>
        return True
    parts = posix_path.split("/")
    return any(marker in parts for marker in LIBRARY_MARKERS)


def _strip_repo_root(posix_path: str, repo_root: str) -> str | None:
    """Return the path relative to ``repo_root`` if it lies inside it."""
    root = repo_root.rstrip("/") + "/"
    # Windows paths are case-insensitive, and the lab and settings may differ in
    # drive-letter case.
    if posix_path.casefold().startswith(root.casefold()):
        return posix_path[len(root) :]
    return None


def _match_suffix(posix_path: str, repo_root: Path) -> str | None:
    """Find the longest suffix of the path that is a file in the repository.

    Handles processes whose checkout lives elsewhere (another machine, a
    container ``/app``) but has the same layout below some directory.
    """
    parts = [part for part in posix_path.split("/") if part and part != "."]
    if ".." in parts:
        return None
    for start in range(len(parts)):
        candidate = "/".join(parts[start:])
        if ":" in candidate:  # still holds a drive letter
            continue
        if (repo_root / candidate).is_file():
            return candidate
    return None


def normalize_path(file_path: str, repo_root: Path | None) -> str | None:
    """Map a frame's file path to a repository-relative POSIX path.

    Returns ``None`` for library frames and for files that are not in the
    repository.
    """
    posix_path = _to_posix(file_path.strip())
    if not posix_path or _is_library_path(posix_path):
        return None
    if repo_root is None:
        return None

    relative = _strip_repo_root(posix_path, _to_posix(str(repo_root)))
    if relative is None:
        relative = _match_suffix(posix_path, repo_root)
    if not relative or _is_library_path(relative):
        return None
    return relative


def normalize_stack_frames(
    raw_frames: Any,
    repo_root: Path | None,
) -> list[dict[str, Any]]:
    """Keep the frames that point into the repository, in their original order.

    Python lists frames outermost first, so the last frame is where the
    exception was raised. Malformed frames are skipped.
    """
    if not isinstance(raw_frames, list):
        return []

    frames: list[dict[str, Any]] = []
    for raw in raw_frames:
        if not isinstance(raw, dict):
            continue
        file_path = raw.get("file")
        line = raw.get("line")
        function = raw.get("function")
        if not isinstance(file_path, str) or type(line) is not int:
            continue
        relative = normalize_path(file_path, repo_root)
        if relative is None:
            continue
        frames.append(
            {
                "file": relative,
                "line": line,
                "function": function if isinstance(function, str) else None,
            }
        )
    return frames


def normalize_event_attributes(
    attributes: dict[str, Any],
    repo_root: Path | None,
) -> dict[str, Any]:
    """Add ``normalized_stack_frames`` when the event carries ``stack_frames``.

    The raw frames stay untouched for provenance.
    """
    if "stack_frames" not in attributes:
        return attributes
    return {
        **attributes,
        "normalized_stack_frames": normalize_stack_frames(
            attributes["stack_frames"], repo_root
        ),
    }


def compute_fingerprint(
    service: str,
    environment: str,
    attributes: dict[str, Any],
) -> str:
    """Group events into incidents.

    Key: service, environment, route (falling back to path) and, when present,
    the exception type, so different errors on one route become different
    incidents. Events without an exception type keep the original key.
    """
    route = attributes.get("route") or attributes.get("path") or "unknown"
    source = f"{service}|{environment}|{route}"

    exception_type = attributes.get("exception_type")
    if isinstance(exception_type, str) and exception_type:
        source = f"{source}|{exception_type}"

    return hashlib.sha256(source.encode("utf-8")).hexdigest()
