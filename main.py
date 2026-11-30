from __future__ import annotations

import argparse
import logging
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import requests
import urllib3
from urllib3.exceptions import InsecureRequestWarning

URL_TEMPLATE = (
    "https://www.casablanca-bourse.com/sites/default/files/bulletins/"
    "{ingestion_year_month}/fr/{file_name}.pdf"
)
FILE_PREFIX = "BCFR_"
OUTLIER_DATE = date(2026, 7, 3)

logger = logging.getLogger("casablanca_bulletins")


def _parse_date(value: date | str) -> date:
    if isinstance(value, date):
        return value
    return date.fromisoformat(value)


def _is_weekend(d: date) -> bool:
    return d.weekday() >= 5  # 5 = Saturday, 6 = Sunday


def _previous_year_month(d: date) -> str:
    first_of_month = d.replace(day=1)
    prev_month_last_day = first_of_month - timedelta(days=1)
    return prev_month_last_day.strftime("%Y-%m")


def get_candidate_year_months(target_date: date) -> list[str]:
    """Return ordered candidate values for `ingestion_year_month`."""
    if target_date < OUTLIER_DATE:
        return ["2026-06"]
    if target_date == OUTLIER_DATE:
        return ["09-2026"]

    current_ym = target_date.strftime("%Y-%m")
    prev_ym = _previous_year_month(target_date)
    return [current_ym, prev_ym]


def build_candidate_urls(target_date: date) -> list[tuple[str, str]]:
    """Return `(ingestion_year_month, url)` pairs for a given bulletin date."""
    file_name = f"{FILE_PREFIX}{target_date.strftime('%Y%m%d')}"
    return [
        (ym, URL_TEMPLATE.format(ingestion_year_month=ym, file_name=file_name))
        for ym in get_candidate_year_months(target_date)
    ]


def _configure_logging(log_level: int = logging.INFO) -> None:
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        formatter = logging.Formatter("%(levelname)s | %(message)s")
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    logger.setLevel(log_level)
    logger.propagate = False
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def _download_single_url(
    session: requests.Session,
    url: str,
    dest_path: Path,
    timeout: int,
) -> bool:
    """Attempt to download a single URL. Returns True on success, False if missing (404)."""
    resp = session.get(url, stream=True, timeout=timeout)
    if resp.status_code == 404:
        return False
    resp.raise_for_status()

    content_type = resp.headers.get("Content-Type", "").lower()
    if "pdf" not in content_type:
        logger.warning("Unexpected Content-Type (%s) for %s", content_type, url)

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_suffix(".pdf.part")
    with tmp_path.open("wb") as f:
        for chunk in resp.iter_content(chunk_size=8192):
            if chunk:
                f.write(chunk)
    tmp_path.replace(dest_path)
    return True


def _run_download_loop(
    start: date,
    end: date,
    path_resolver,
    *,
    verify_ssl: bool,
    suppress_warnings: bool,
    timeout: int,
    sleep_seconds: float,
    skip_weekends: bool,
    overwrite: bool,
) -> list[Path]:
    if end < start:
        raise ValueError(f"end_date ({end}) must be on or after start_date ({start})")
    if sleep_seconds < 0:
        raise ValueError(f"sleep_seconds ({sleep_seconds}) must be non-negative")

    if suppress_warnings and not verify_ssl:
        urllib3.disable_warnings(category=InsecureRequestWarning)

    downloaded: list[Path] = []
    current = start

    with requests.Session() as session:
        session.headers.update({"User-Agent": "Mozilla/5.0"})
        session.verify = verify_ssl

        while current <= end:
            if skip_weekends and _is_weekend(current):
                logger.debug("Skip %s (weekend)", current)
                current += timedelta(days=1)
                continue

            file_name = f"{FILE_PREFIX}{current.strftime('%Y%m%d')}.pdf"
            dest_path = path_resolver(current, file_name)

            if dest_path.exists() and not overwrite:
                logger.info("Skip %s (already exists)", dest_path)
                downloaded.append(dest_path)
                current += timedelta(days=1)
                continue

            saved = False
            for ym, url in build_candidate_urls(current):
                try:
                    if _download_single_url(session, url, dest_path, timeout=timeout):
                        logger.info("Downloaded %s (ym=%s)", dest_path, ym)
                        downloaded.append(dest_path)
                        saved = True
                        break
                except requests.RequestException as exc:
                    logger.error("Request failed for %s (%s): %s", file_name, ym, exc)
                    break

            if not saved:
                logger.debug("No bulletin found for %s (holiday or missing)", current)

            current += timedelta(days=1)
            if sleep_seconds > 0 and current <= end:
                time.sleep(sleep_seconds)

    return downloaded


def download_bulletins(
    start_date: date | str,
    end_date: date | str,
    output_dir: str | Path = ".",
    *,
    verify_ssl: bool = False,
    suppress_warnings: bool = True,
    timeout: int = 30,
    sleep_seconds: float = 0.0,
    skip_weekends: bool = True,
    overwrite: bool = False,
    log_level: int = logging.INFO,
) -> list[Path]:
    """Download BCFR bulletins for `[start_date, end_date]` inclusive into `output_dir`."""
    _configure_logging(log_level)
    start = _parse_date(start_date)
    end = _parse_date(end_date)
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    downloaded = _run_download_loop(
        start,
        end,
        lambda _d, fname: out_dir / fname,
        verify_ssl=verify_ssl,
        suppress_warnings=suppress_warnings,
        timeout=timeout,
        sleep_seconds=sleep_seconds,
        skip_weekends=skip_weekends,
        overwrite=overwrite,
    )
    logger.info(
        "Done: %d/%d bulletins available in %s",
        len(downloaded),
        (end - start).days + 1,
        out_dir,
    )
    return downloaded


def download_bulletins_by_month(
    start_date: date | str,
    end_date: date | str,
    base_dir: str | Path = "bulletins",
    *,
    verify_ssl: bool = False,
    suppress_warnings: bool = True,
    timeout: int = 30,
    sleep_seconds: float = 0.0,
    skip_weekends: bool = True,
    overwrite: bool = False,
    log_level: int = logging.INFO,
) -> list[Path]:
    """Download BCFR bulletins into `<base_dir>/YYYY/YYYY-MM/BCFR_YYYYMMDD.pdf`."""
    _configure_logging(log_level)
    start = _parse_date(start_date)
    end = _parse_date(end_date)
    root_dir = Path(base_dir)
    root_dir.mkdir(parents=True, exist_ok=True)

    def resolve_monthly_path(d: date, fname: str) -> Path:
        return root_dir / d.strftime("%Y") / d.strftime("%Y-%m") / fname

    downloaded = _run_download_loop(
        start,
        end,
        resolve_monthly_path,
        verify_ssl=verify_ssl,
        suppress_warnings=suppress_warnings,
        timeout=timeout,
        sleep_seconds=sleep_seconds,
        skip_weekends=skip_weekends,
        overwrite=overwrite,
    )
    logger.info(
        "Done: %d/%d bulletins available under %s/YYYY/YYYY-MM",
        len(downloaded),
        (end - start).days + 1,
        root_dir,
    )
    return downloaded


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Download Casablanca Bourse BCFR PDF bulletins over a date range."
    )
    parser.add_argument("--start-date", required=True, help="Start date (YYYY-MM-DD)")
    parser.add_argument("--end-date", required=True, help="End date (YYYY-MM-DD)")
    parser.add_argument(
        "--output-dir",
        default=".",
        help="Directory to save downloaded PDFs (default: .)",
    )
    parser.add_argument(
        "--sleep",
        type=float,
        default=0.0,
        help="Sleep duration in seconds between dates (default: 0.0)",
    )
    parser.add_argument(
        "--include-weekends",
        action="store_true",
        help="Also check Saturday and Sunday dates",
    )
    parser.add_argument(
        "--verify-ssl",
        action="store_true",
        help="Enable TLS certificate verification (disabled by default for this host)",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Re-download files even if they already exist",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=30,
        help="Per-request timeout in seconds (default: 30)",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Show skipped weekends and dates with no bulletin found",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    level = logging.DEBUG if args.verbose else logging.INFO
    download_bulletins(
        start_date=args.start_date,
        end_date=args.end_date,
        output_dir=args.output_dir,
        verify_ssl=args.verify_ssl,
        timeout=args.timeout,
        sleep_seconds=args.sleep,
        skip_weekends=not args.include_weekends,
        overwrite=args.overwrite,
        log_level=level,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
