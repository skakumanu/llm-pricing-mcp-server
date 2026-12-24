#!/usr/bin/env python3
"""Rebuild ``data/ip_countries.bin.xz``, the table that says which country an address belongs to.

The server never looks an address up anywhere else (``src/services/ip_country.py``). This script runs
monthly from ``.github/workflows/refresh-ip-countries.yml``, which opens a PR a human merges, or by hand:

    python scripts/refresh_ip_countries.py                                   # report only
    python scripts/refresh_ip_countries.py --apply                           # rewrite the table
    python scripts/refresh_ip_countries.py --from-file user-country.csv --apply   # offline

Source: ``user-country`` by sapics/ip-location-db, in the public domain (PDDL 1.0). The download must match
the SHA-256 published beside it. Before anything is written the new table must read back correctly, be of
a plausible size, place a few long-standing addresses where they belong, and agree with the current table
on almost all addresses (``--max-change-pct``, unless ``--force``). On any failure the reason is printed,
the old file stays and the exit status is 0: the next run tries again.
"""
import argparse
import csv
import hashlib
import io
import ipaddress
import os
import random
import sys
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Iterable, List, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.services.ip_country import COUNTRY_NAMES, CountryTable, Range, decode, encode  # noqa: E402

DEFAULT_OUT = ROOT / "data" / "ip_countries.bin.xz"
RELEASES = "https://github.com/sapics/ip-location-db/releases/download"
DATA_URL = f"{RELEASES}/latest/user-country.csv"
CHECKSUM_URL = f"{RELEASES}/checksum/user-country.csv.sha256"
SOURCE = "user-country, sapics/ip-location-db (github.com/sapics/ip-location-db)"
LICENSE = "PDDL-1.0"
MAX_DOWNLOAD = 150_000_000
MIN_RANGES = {4: 100_000, 6: 100_000}
MIN_COUNTRIES = 200
DEFAULT_MAX_CHANGE_PCT = 5.0
# Networks that have been in one country for many years.
KNOWN = {
    "8.8.8.8": "US", "128.30.2.36": "US", "193.0.6.139": "NL", "129.132.19.216": "CH", "133.11.0.1": "JP",
    "130.88.98.249": "GB", "2001:67c:2e8:22::c100:68b": "NL",
}

# Codes outside ISO 3166-1 that the source uses for a place that has one. Any other unlisted code (such as
# the retired AN) becomes "no country"; more than a handful of them means the file is not what we expect.
SAME_PLACE = {"AC": "SH", "TA": "SH"}
MAX_UNKNOWN_ROWS = 100


class RefreshError(Exception):
    """Any reason the table must not be rewritten."""


def _get(url: str, limit: int) -> bytes:
    if not url.startswith("https://"):
        raise RefreshError("only https downloads")
    with urllib.request.urlopen(url, timeout=120) as response:  # nosec B310 — https only, checked above
        body = response.read(limit + 1)
    if len(body) > limit:
        raise RefreshError(f"{url} is larger than expected")
    return body


def download() -> str:
    data = _get(DATA_URL, MAX_DOWNLOAD)
    published = _get(CHECKSUM_URL, 1000).decode("ascii", "replace").split()
    if not published or published[0].lower() != hashlib.sha256(data).hexdigest():
        raise RefreshError("the download does not match its published SHA-256")
    return data.decode("ascii")


def parse(text: str) -> Tuple[List[Range], List[Range]]:
    """CSV rows ``first,last,country`` -> where each IPv4 and IPv6 range starts, gaps included."""
    rows: dict = {4: [], 6: []}
    unknown = 0
    for number, row in enumerate(csv.reader(io.StringIO(text)), 1):
        try:
            first, last = (ipaddress.ip_address(value) for value in row[:2])
            country = SAME_PLACE.get(row[2], row[2])
        except (ValueError, IndexError) as exc:
            raise RefreshError(f"row {number} is not a range") from exc
        if first.version != last.version or first > last:
            raise RefreshError(f"row {number} is not a range")
        if country not in COUNTRY_NAMES:
            country = ""
            unknown += 1
        rows[first.version].append((int(first), int(last), country))
    if unknown > MAX_UNKNOWN_ROWS:
        raise RefreshError(f"{unknown} rows have an unknown country")
    # IPv6 is kept to the first 64 bits, the part that names a network.
    return _starts(rows[4], 32, 0), _starts(rows[6], 128, 64)


def _starts(rows: Iterable[Tuple[int, int, str]], bits: int, drop: int) -> List[Range]:
    """Where every range starts, gaps included. Ranges that share one block of ``2 ** drop`` addresses
    can't be told apart afterwards: the first one keeps the block."""
    out: List[Range] = []

    def _add(start: int, country: str) -> None:
        if not out or out[-1][1] != country:
            out.append((start, country))

    previous = end = -1  # last address, and last block, handled so far
    for first, last, country in sorted(rows):
        if first <= previous:
            raise RefreshError("two ranges overlap")
        previous = last
        low, high = max(first >> drop, end + 1), last >> drop
        if low > high:
            continue
        if low > end + 1:
            _add(end + 1, "")
        _add(low, country)
        end = high
    if end + 1 < 1 << (bits - drop):
        _add(end + 1, "")
    return out


def check(table: CountryTable) -> None:
    sizes = {4: len(table.v4_starts), 6: len(table.v6_starts)}
    for family, least in MIN_RANGES.items():
        if sizes[family] < least:
            raise RefreshError(f"only {sizes[family]} IPv{family} ranges")
    if len(table.countries) < MIN_COUNTRIES:
        raise RefreshError(f"only {len(table.countries)} countries")
    wrong = {a: table.country_of(a) for a, country in KNOWN.items() if table.country_of(a) != country}
    if wrong:
        raise RefreshError(f"known addresses are misplaced: {wrong}")


def changed_pct(old: CountryTable, new: CountryTable, samples: int = 50_000) -> float:
    """Share of public IPv4 addresses that the two tables place in different countries."""
    rng, seen, moved = random.Random(1), 0, 0  # nosec B311 — a sample, not a secret
    while seen < samples:
        address = ipaddress.IPv4Address(rng.getrandbits(32))
        if address.is_global:
            seen += 1
            moved += old.country_of(address) != new.country_of(address)
    return 100.0 * moved / samples


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="write the table (default: report only)")
    parser.add_argument("--from-file", help="read this CSV instead of downloading it")
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--max-change-pct", type=float, default=DEFAULT_MAX_CHANGE_PCT)
    parser.add_argument("--force", action="store_true", help="accept a larger change")
    args = parser.parse_args(argv)
    out = Path(args.out)
    try:
        text = Path(args.from_file).read_text(encoding="ascii") if args.from_file else download()
        v4, v6 = parse(text)
        today = datetime.now(UTC).date().isoformat()
        blob = encode(v4, v6, today, SOURCE, LICENSE)
        table = decode(blob)
        check(table)
        if out.exists():
            pct = changed_pct(decode(out.read_bytes()), table)
            print(f"{pct:.2f}% of public IPv4 addresses changed country since the current table")
            if pct > args.max_change_pct and not args.force:
                raise RefreshError(f"more than {args.max_change_pct}% changed; look at it, then use --force")
    except Exception as exc:
        print(f"Country table NOT refreshed: {exc}")
        return 0
    print(f"{len(table.countries) - 1} countries, {len(v4)} IPv4 and {len(v6)} IPv6 ranges, {len(blob)} bytes")
    if args.apply:
        temporary = out.with_name(out.name + ".new")
        temporary.write_bytes(blob)
        os.replace(temporary, out)
        print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
