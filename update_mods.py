"""
Download the latest compatible Minecraft mods from Modrinth and CurseForge.

Designed for non-programmers: fill in config.yaml, paste URLs into mods.txt,
and run `python update_mods.py`.
"""
import json
import os
import shutil
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Tuple
from urllib.parse import urlparse

import requests
import yaml


CONFIG_FILE = Path("config.yaml")
CONFIG_TEMPLATE = Path("config.example.yaml")
MODS_FILE = Path("mods.txt")
MODS_TEMPLATE = Path("mods.example.txt")

MODRINTH_API = "https://api.modrinth.com/v2"
CURSEFORGE_API = "https://api.curseforge.com/v1"

print()
print()
print()
print()
print("================================================================")
print("================================================================")
print("================================================================")
print("================================================================")
print("================================================================")
print()
print()
print()
print()
class UserMessage(Exception):
    """Raised for expected issues that should be shown to the user."""


@dataclass
class Config:
    minecraft_version: str
    mod_loader: Optional[str]
    output_folder: Path
    curseforge_api_key: str
    timeout_seconds: int
    log_file: Optional[Path]


def copy_template_if_missing(target: Path, template: Path, description: str) -> None:
    """
    Copy a template file to the target location if it does not exist.
    Intended to guide first-time users.
    """
    if target.exists():
        return
    if not template.exists():
        raise UserMessage(f"Missing required template file: {template}")
    shutil.copy(template, target)
    print(f"Created {target} from {template}. Please edit it and run again.")
    raise SystemExit(1)


def load_config() -> Config:
    """Load configuration from config.yaml, creating it from the example if needed."""
    copy_template_if_missing(CONFIG_FILE, CONFIG_TEMPLATE, "config file")

    try:
        with CONFIG_FILE.open("r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except yaml.YAMLError as exc:
        raise UserMessage(f"Could not read config.yaml: {exc}")

    minecraft_version = str(data.get("minecraft_version", "1.21.11"))
    mod_loader_raw = data.get("mod_loader")
    mod_loader = mod_loader_raw.lower() if mod_loader_raw else None

    output_folder = Path(data.get("output_folder", "downloaded_mods"))
    curseforge_api_key = str(data.get("curseforge_api_key", "")).strip()
    timeout_seconds = int(data.get("timeout_seconds", 20))
    log_file_value = data.get("log_file") or ""
    log_file = Path(log_file_value) if str(log_file_value).strip() else None

    return Config(
        minecraft_version=minecraft_version,
        mod_loader=mod_loader,
        output_folder=output_folder,
        curseforge_api_key=curseforge_api_key,
        timeout_seconds=timeout_seconds,
        log_file=log_file,
    )


def load_mod_links() -> List[str]:
    """Read mod URLs from mods.txt, creating an example file if missing."""
    copy_template_if_missing(MODS_FILE, MODS_TEMPLATE, "mod list")
    lines: List[str] = []
    with MODS_FILE.open("r", encoding="utf-8") as f:
        for line in f:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            lines.append(stripped)
    if not lines:
        raise UserMessage("mods.txt is empty. Add some Modrinth or CurseForge links and try again.")
    return lines


def setup_logging(log_file: Optional[Path]) -> None:
    """Mirror stdout to a log file if requested."""
    if not log_file:
        return
    log_file.parent.mkdir(parents=True, exist_ok=True)
    # Simple tee to file
    class Tee:
        def __init__(self, file_path: Path):
            self.file_path = file_path
            self.file_handle = file_path.open("a", encoding="utf-8")

        def write(self, data: str) -> int:
            self.file_handle.write(data)
            return sys.__stdout__.write(data)

        def flush(self) -> None:
            self.file_handle.flush()
            sys.__stdout__.flush()

    sys.stdout = Tee(log_file)  # type: ignore[assignment]


def parse_provider(url: str) -> Tuple[str, str]:
    """Return provider ('modrinth' or 'curseforge') and slug from a project URL."""
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    path_parts = [p for p in parsed.path.split("/") if p]

    if "modrinth.com" in host:
        # Expect /mod/<slug>
        if len(path_parts) >= 2 and path_parts[0] == "mod":
            return "modrinth", path_parts[1]
        if path_parts:
            return "modrinth", path_parts[-1]
        raise UserMessage(f"Could not parse Modrinth slug from URL: {url}")

    if "curseforge.com" in host:
        if not path_parts:
            raise UserMessage(f"Could not parse CurseForge slug from URL: {url}")
        return "curseforge", path_parts[-1]

    raise UserMessage(f"Unrecognized provider for URL: {url}")


def fetch_modrinth_latest(slug: str, cfg: Config) -> Optional[dict]:
    """Fetch the latest Modrinth version matching the config."""
    url = f"{MODRINTH_API}/project/{slug}/version"
    try:
        resp = requests.get(url, timeout=cfg.timeout_seconds)
        resp.raise_for_status()
        versions = resp.json()
    except requests.RequestException as exc:
        print(f"[ERROR] Modrinth request failed for {slug}: {exc}")
        return None
    except ValueError:
        print(f"[ERROR] Bad JSON from Modrinth for {slug}")
        return None

    def is_match(v: dict) -> bool:
        if cfg.minecraft_version not in v.get("game_versions", []):
            return False
        loaders = v.get("loaders", [])
        if cfg.mod_loader and loaders and cfg.mod_loader not in [l.lower() for l in loaders]:
            return False
        return True

    matching = [v for v in versions if is_match(v)]
    if not matching:
        return None

    matching.sort(key=lambda v: v.get("date_published", ""), reverse=True)
    return matching[0]


def resolve_curseforge_mod_id(slug: str, cfg: Config) -> Optional[int]:
    """Resolve a CurseForge slug to a project ID using the search endpoint."""
    if not cfg.curseforge_api_key:
        print(f"[SKIP] CurseForge mod '{slug}' requires an API key. Add it to config.yaml.")
        return None
    params = {"gameId": 432, "slug": slug}
    headers = {"x-api-key": cfg.curseforge_api_key}
    try:
        resp = requests.get(
            f"{CURSEFORGE_API}/mods/search",
            headers=headers,
            params=params,
            timeout=cfg.timeout_seconds,
        )
        resp.raise_for_status()
        data = resp.json()
    except requests.RequestException as exc:
        print(f"[ERROR] CurseForge search failed for {slug}: {exc}")
        return None
    except ValueError:
        print(f"[ERROR] Bad JSON from CurseForge search for {slug}")
        return None

    mods = data.get("data") or []
    if not mods:
        print(f"[WARN] Could not find CurseForge project for slug '{slug}'.")
        return None
    return mods[0].get("id")


def fetch_curseforge_latest(mod_id: int, cfg: Config) -> Optional[dict]:
    """Fetch the latest CurseForge file that matches the config."""
    headers = {"x-api-key": cfg.curseforge_api_key}
    params = {"gameVersion": cfg.minecraft_version, "pageSize": 50}
    try:
        resp = requests.get(
            f"{CURSEFORGE_API}/mods/{mod_id}/files",
            headers=headers,
            params=params,
            timeout=cfg.timeout_seconds,
        )
        resp.raise_for_status()
        data = resp.json()
    except requests.RequestException as exc:
        print(f"[ERROR] CurseForge request failed for mod {mod_id}: {exc}")
        return None
    except ValueError:
        print(f"[ERROR] Bad JSON from CurseForge for mod {mod_id}")
        return None

    files = data.get("data") or []
    if not files:
        return None

    loader_word = (cfg.mod_loader or "").lower()

    def is_match(file_data: dict) -> bool:
        game_versions = [gv.lower() for gv in file_data.get("gameVersions", [])]
        if cfg.minecraft_version.lower() not in game_versions:
            return False
        if loader_word:
            # CurseForge often stores loader names among gameVersions (e.g., "Fabric", "Forge")
            if not any(loader_word == gv for gv in game_versions):
                return False
        return True

    matching = [f for f in files if is_match(f)]
    if not matching:
        return None

    matching.sort(key=lambda f: f.get("fileDate", ""), reverse=True)
    return matching[0]


def download_file(url: str, dest: Path, cfg: Config) -> bool:
    """Download a file to dest. Returns True on success."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        with requests.get(url, stream=True, timeout=cfg.timeout_seconds) as r:
            r.raise_for_status()
            with dest.open("wb") as f:
                for chunk in r.iter_content(chunk_size=8192):
                    if chunk:
                        f.write(chunk)
        return True
    except requests.RequestException as exc:
        print(f"[ERROR] Download failed for {url}: {exc}")
        return False


def process_mod(url: str, cfg: Config) -> Tuple[str, str]:
    """Process a single mod URL. Returns status tag and message."""
    try:
        provider, slug = parse_provider(url)
    except UserMessage as exc:
        return "[SKIP]", str(exc)

    if provider == "modrinth":
        version = fetch_modrinth_latest(slug, cfg)
        if not version:
            return "[NO COMPATIBLE VERSION]", f"{slug} for Minecraft {cfg.minecraft_version}"
        file_info = version.get("files", [])
        if not file_info:
            return "[ERROR]", f"No files listed for Modrinth mod {slug}"
        primary_file = file_info[0]
        filename = primary_file.get("filename") or f"{slug}.jar"
        download_url = primary_file.get("url")
        if not download_url:
            return "[ERROR]", f"No download URL for Modrinth mod {slug}"
        saved = download_file(download_url, cfg.output_folder / filename, cfg)
        if saved:
            ver_name = version.get("version_number") or version.get("name") or "latest"
            return "[SUCCESS]", f"{slug} {ver_name} (saved as {filename})"
        return "[ERROR]", f"Failed to download {slug}"

    if provider == "curseforge":
        mod_id = resolve_curseforge_mod_id(slug, cfg)
        if not mod_id:
            return "[SKIP]", f"Skipped CurseForge mod '{slug}'"
        version = fetch_curseforge_latest(mod_id, cfg)
        if not version:
            return "[NO COMPATIBLE VERSION]", f"{slug} for Minecraft {cfg.minecraft_version}"
        download_url = version.get("downloadUrl")
        filename = version.get("fileName") or f"{slug}.jar"
        if not download_url:
            return "[ERROR]", f"No download URL for CurseForge mod {slug}"
        saved = download_file(download_url, cfg.output_folder / filename, cfg)
        if saved:
            display_name = version.get("displayName") or version.get("fileName")
            return "[SUCCESS]", f"{display_name} (saved as {filename})"
        return "[ERROR]", f"Failed to download {slug}"

    return "[SKIP]", f"Unsupported provider for URL {url}"


def print_summary(total: int, successes: int, incompatible: int, errors: int, skipped: int) -> None:
    """Print a summary of the run."""
    print("\nSummary")
    print("-" * 40)
    print(f"Total mods processed: {total}")
    print(f"Downloaded successfully: {successes}")
    print(f"No compatible version: {incompatible}")
    print(f"Skipped/needs attention: {skipped}")
    print(f"Errors: {errors}")


def main() -> None:
    try:
        cfg = load_config()
        setup_logging(cfg.log_file)
        mod_links = load_mod_links()
    except UserMessage as exc:
        print(exc)
        return
    except SystemExit:
        return

    successes = incompatible = errors = skipped = 0

    for url in mod_links:
        status, message = process_mod(url, cfg)
        print(f"{status} {message}")
        if status == "[SUCCESS]":
            successes += 1
        elif status == "[NO COMPATIBLE VERSION]":
            incompatible += 1
        elif status == "[SKIP]":
            skipped += 1
        else:
            errors += 1

    print_summary(len(mod_links), successes, incompatible, errors, skipped)
    print()
    print()
    print()
    print()
    print("================================================================")
    print("================================================================")
    print("================================================================")
    print("================================================================")
    print("================================================================")
    print()
    print()
    print()
    print()


if __name__ == "__main__":
    main()
    
