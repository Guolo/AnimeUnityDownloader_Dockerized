"""Utilities for handling file downloads with progress tracking."""

from __future__ import annotations

import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import unquote

from .config import (
    DOWNLOAD_WORKERS,
    LARGE_FILE_CHUNK_SIZE,
    THRESHOLDS,
)
from .progress_utils import save_progress_json

if TYPE_CHECKING:
    from requests import Response


def remove_special_characters(input_string: str) -> str:
    """Remove special characters from the input string."""
    return re.sub(r"[^a-zA-Z0-9_.-]", "", input_string)


def get_episode_filename(
    download_link: str,
    response: Response | None = None,
) -> str | None:
    """Extract a sanitized .mp4 filename from response headers or URL."""
    if response is not None:
        disposition = response.headers.get("Content-Disposition", "")
        match = re.search(
            r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?',
            disposition,
            re.IGNORECASE,
        )
        if match:
            cleaned = remove_special_characters(unquote(match.group(1).strip()))
            if cleaned.lower().endswith(".mp4"):
                return cleaned

        final_path_name = unquote(response.url.split("?")[0].rstrip("/").split("/")[-1])
        cleaned_url_name = remove_special_characters(final_path_name)
        if cleaned_url_name.lower().endswith(".mp4"):
            return cleaned_url_name

    if download_link and "=" in download_link:
        filename = unquote(download_link.split("=")[-1])
        cleaned = remove_special_characters(filename)
        if cleaned.lower().endswith(".mp4"):
            return cleaned

    return None


def get_chunk_size(file_size: int) -> int:
    """Determine the optimal chunk size based on the file size."""
    for threshold, chunk_size in THRESHOLDS:
        if file_size < threshold:
            return chunk_size

    return LARGE_FILE_CHUNK_SIZE


def save_file_with_progress(
    response: Response,
    final_path: str,
    task_info: tuple,
) -> None:
    """Save a file to the specified path while tracking and persisting progress."""
    episode_index, anime_name, episodes_progress, progress_lock = task_info
    file_size = int(response.headers.get("Content-Length", -1))
    chunk_size = get_chunk_size(file_size)
    total_downloaded = 0

    with Path(final_path).open("wb") as file:
        for chunk in response.iter_content(chunk_size=chunk_size):
            if chunk:
                file.write(chunk)
                total_downloaded += len(chunk)
                percentage = (
                    (total_downloaded / file_size) * 100 if file_size > 0 else 0.0
                )
                with progress_lock:
                    episodes_progress[episode_index]["percentage"] = percentage
                    save_progress_json(anime_name, episodes_progress)

    # Final save to mark episode as 100% done
    with progress_lock:
        episodes_progress[episode_index]["percentage"] = 100.0
        save_progress_json(anime_name, episodes_progress)


def run_in_parallel(
    func: callable,
    items: list,
    anime_name: str,
    *args: tuple,
) -> list[bool]:
    """Execute a function in parallel for a list of items, tracking progress.

    Progress for every item is kept in a shared dict (protected by a lock) and
    persisted to ``progress.json`` after each update, so the web frontend can
    poll it. There is no terminal UI involved.

    ``func`` must return ``True`` on success and ``False`` on failure. An
    exception raised by a worker is logged and counted as a failure. Returns
    one bool per item, in order.
    """
    num_items = len(items)
    episodes_progress: dict[int, dict] = {
        indx + 1: {"label": f"Episode {indx + 1}/{num_items}", "percentage": 0.0}
        for indx in range(num_items)
    }
    progress_lock = threading.Lock()
    results: list[bool] = []

    with ThreadPoolExecutor(max_workers=DOWNLOAD_WORKERS) as executor:
        futures = [
            executor.submit(
                func,
                item,
                *args,
                (indx + 1, anime_name, episodes_progress, progress_lock),
            )
            for indx, item in enumerate(items)
        ]
        for future in futures:
            try:
                results.append(bool(future.result()))

            except Exception:  # noqa: BLE001
                logging.exception("Download worker failed")
                results.append(False)

    return results
