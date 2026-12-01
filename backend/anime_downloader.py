"""Module to download anime episodes from a given AnimeUnity URL.

It extracts the anime ID, formats the anime name, retrieves episode URLs, and
downloads episodes concurrently.

Usage:
    - Run the script with the URL of the anime page as a command-line argument.
    - It will create a directory structure in the 'Downloads' folder based on
      the anime name where each episode will be downloaded.

Exit codes (used by the web frontend's scheduler):
    - 0: everything requested was downloaded.
    - 1: generic error, or at least one episode failed to download.
    - 2: no matching episodes found (e.g. not released yet).
"""

from __future__ import annotations

import asyncio
import logging
import random
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import requests

from src.config import (
    DEFAULT_LANGUAGE,
    DOWNLOAD_QUALITIES,
    HTTP_STATUS_OK,
    parse_arguments,
)
from src.crawler.crawler import Crawler
from src.download_utils import (
    get_episode_filename,
    remove_special_characters,
    run_in_parallel,
    save_file_with_progress,
)
from src.file_utils import create_download_directory
from src.general_utils import (
    fetch_page_httpx,
    prepare_cloudscraper_session,
)


def download_episode(
    download_link: str,
    download_path: str,
    episode_number: str,
    task_info: tuple,
    retries: int = 4,
) -> bool:
    """Download an episode from /episode-videos/{id}/download with quality fallback.

    Returns True if the episode was saved, False if every attempt failed.
    """
    parsed_download_link = urlparse(download_link)
    headers = {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,video/mp4,*/*;q=0.8",
        "Referer": f"{parsed_download_link.scheme}://{parsed_download_link.netloc}/",
    }

    for attempt in range(retries):
        try:
            scraper = prepare_cloudscraper_session()
            response = None

            for quality in DOWNLOAD_QUALITIES:
                res = scraper.get(
                    f"{download_link}?quality={quality}",
                    stream=True,
                    headers=headers,
                    timeout=20,
                    allow_redirects=True,
                )

                content_type = res.headers.get("Content-Type", "").lower()
                if (
                    res.status_code == HTTP_STATUS_OK
                    and "text/html" not in content_type
                ):
                    response = res
                    break

                logging.warning(
                    "Episode %s (%sp) returned status %s (%s)",
                    episode_number,
                    quality,
                    res.status_code,
                    content_type,
                )
                res.close()

            if response is None:
                msg = f"No valid MP4 stream found for episode {episode_number}"
                raise requests.RequestException(msg)  # noqa: TRY301

        except requests.RequestException as req_err:
            logging.warning(
                "Attempt %d/%d failed for episode %s: %s",
                attempt + 1,
                retries,
                episode_number,
                req_err,
            )
            if attempt < retries - 1:
                time.sleep(10 * (attempt + 1) + random.uniform(1, 2))  # noqa: S311

        else:
            with response:
                filename = get_episode_filename(
                    download_link,
                    response,
                ) or get_hls_episode_filename(download_path, episode_number)
                save_file_with_progress(
                    response,
                    Path(download_path) / filename,
                    task_info,
                )
            return True

    logging.error("Giving up on episode %s after %d attempts", episode_number, retries)
    return False


def get_hls_episode_filename(download_path: str, episode_number: str) -> str:
    """Build the file name of an episode downloaded from its HLS stream."""
    anime_name = remove_special_characters(Path(download_path).name.replace(" ", "_"))
    return f"{anime_name}_Ep_{episode_number.zfill(2)}.mp4"


def process_video_url(
    episode: tuple[str, str | None],
    download_path: str,
    task_info: tuple,
) -> bool:
    """Download an episode from its direct download endpoint."""
    episode_number, video_url = episode
    if video_url is None:
        logging.error("Missing download URL for episode %s", episode_number)
        return False

    return download_episode(video_url, download_path, episode_number, task_info)


def download_anime(
    anime_name: str,
    episodes: list[tuple[str, str | None]],
    download_path: str,
) -> bool:
    """Download episodes of a specified anime from provided video URLs.

    Progress is tracked internally and persisted to ``progress.json`` so the
    web frontend can display it; there is no terminal UI.
    Returns True only if every episode was downloaded.
    """
    results = run_in_parallel(process_video_url, episodes, anime_name, download_path)
    return all(results)


async def process_anime_download(
    url: str,
    episodes_range: tuple = (None, None),
    episodes: list[int] | None = None,
    custom_path: str | None = None,
    subfolder: str | None = None,
    language: str = DEFAULT_LANGUAGE,
) -> None:
    """Process the download of an anime from the specified URL."""
    soup = fetch_page_httpx(url)
    crawler = Crawler(
        url=url,
        episodes_range=episodes_range,
        episodes=episodes,
        soup=soup,
        language=language,
    )
    anime_name = crawler.extract_anime_name(soup, url)
    download_path = create_download_directory(
        anime_name, custom_path=custom_path, subfolder=subfolder,
    )
    found_episodes = await crawler.collect_episodes()

    if not found_episodes:
        message = (
            f"No matching episodes found for '{anime_name}' "
            f"(requested episodes={episodes}, range={episodes_range}). "
            "The episode may not be available yet."
        )
        logging.error(message)
        sys.exit(2)  # Exit code 2 = "nothing to download", distinct from a generic error

    if not download_anime(anime_name, found_episodes, download_path):
        sys.exit(1)  # At least one episode failed: do not report success


def parse_episodes_list(episodes_raw: list[str] | None) -> list[int] | None:
    """Parse episode tokens into a sorted list of ints.

    Accepts tokens like ['1,3,7,12'] or ['1,', '3,', '7', '12'] or ['1', '3', '7'].
    """
    if episodes_raw is None:
        return None

    merged = ",".join(episodes_raw)
    return sorted(
        int(episode.strip()) for episode in merged.split(",") if episode.strip()
    )


async def main() -> None:
    """Execute the script to download anime episodes from a given AnimeUnity URL."""
    args = parse_arguments()
    episodes = parse_episodes_list(args.episodes)
    await process_anime_download(
        args.url,
        episodes_range=(args.start, args.end),
        episodes=episodes,
        custom_path=args.custom_path,
        subfolder=args.subfolder,
        language=args.lang,
    )


if __name__ == "__main__":
    asyncio.run(main())
