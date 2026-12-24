"""Which country a network address belongs to, answered on this server (v1.99.6).

``data/ip_countries.bin.xz`` lists where each country's address ranges start. It is read once, at first
use, and every answer comes from memory: no address leaves the server and nothing is fetched while a
request waits. ``scripts/refresh_ip_countries.py`` rebuilds the file every month from ``user-country`` by
sapics/ip-location-db, which is in the public domain (PDDL 1.0: commercial use allowed, no credit needed).

The file, xz-compressed: one line of JSON (format, retrieved, source, license, countries, and the number
of IPv4 and IPv6 ranges), then for each family the distance of every range from the one before (4 bytes
for IPv4, 8 for the first half of an IPv6 address, high byte first) and the country of every range (1 byte,
a position in ``countries``; 0 is "no country").
"""
import ipaddress
import json
import logging
import lzma
import sys
from array import array
from bisect import bisect_right
from dataclasses import dataclass
from functools import lru_cache
from itertools import accumulate
from pathlib import Path
from typing import List, Optional, Sequence, Tuple, Union

logger = logging.getLogger(__name__)

FORMAT = 1
DEFAULT_PATH = Path(__file__).resolve().parents[2] / "data" / "ip_countries.bin.xz"

Range = Tuple[int, str]  # (first address of the range, country or "")
Address = Union[ipaddress.IPv4Address, ipaddress.IPv6Address]


@dataclass(frozen=True)
class CountryTable:
    retrieved: str
    source: str
    countries: Tuple[str, ...]
    v4_starts: Sequence[int]
    v4_countries: bytes
    v6_starts: Sequence[int]
    v6_countries: bytes

    def country_of(self, address: Union[str, Address]) -> Optional[str]:
        """ISO 3166 two-letter code, or None for an address no country is listed for."""
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            return None
        if ip.version == 6:
            inner = ip.ipv4_mapped
            if inner is None:
                return self._find(self.v6_starts, self.v6_countries, int(ip) >> 64)
            ip = inner
        return self._find(self.v4_starts, self.v4_countries, int(ip))

    def _find(self, starts: Sequence[int], countries: bytes, value: int) -> Optional[str]:
        at = bisect_right(starts, value) - 1
        return (self.countries[countries[at]] or None) if at >= 0 else None


def _pack(type_code: str, ranges: List[Range], index: dict) -> bytes:
    steps, before = array(type_code), 0
    for start, _ in ranges:
        steps.append(start - before)
        before = start
    if sys.byteorder == "little":
        steps.byteswap()
    return steps.tobytes() + bytes(index[country] for _, country in ranges)


def encode(v4: List[Range], v6: List[Range], retrieved: str, source: str, license_name: str) -> bytes:
    countries = ["", *sorted({c for _, c in [*v4, *v6] if c})]
    index = {c: i for i, c in enumerate(countries)}
    head = {"format": FORMAT, "retrieved": retrieved, "source": source, "license": license_name,
            "countries": countries, "v4": len(v4), "v6": len(v6)}
    body = json.dumps(head).encode("ascii") + b"\n" + _pack("I", v4, index) + _pack("Q", v6, index)
    # An 8 MB dictionary holds the whole table; the preset's 64 MB one would cost the reader that much memory.
    return lzma.compress(body, filters=[{"id": lzma.FILTER_LZMA2, "preset": 9, "dict_size": 8 << 20}])


def decode(blob: bytes) -> CountryTable:
    """Raises ValueError (or lzma.LZMAError) when the file is not a complete table."""
    line, _, body = lzma.decompress(blob).partition(b"\n")
    head = json.loads(line)
    n4, n6 = int(head["v4"]), int(head["v6"])
    if head["format"] != FORMAT or min(n4, n6) < 1 or len(body) != 5 * n4 + 9 * n6:
        raise ValueError("not a complete country table")

    def _starts(type_code: str, raw: bytes) -> Sequence[int]:
        steps = array(type_code)
        steps.frombytes(raw)
        if sys.byteorder == "little":
            steps.byteswap()
        return array(type_code, accumulate(steps))

    v6_at = 5 * n4
    table = CountryTable(
        retrieved=str(head["retrieved"]), source=str(head["source"]), countries=tuple(head["countries"]),
        v4_starts=_starts("I", body[:4 * n4]), v4_countries=body[4 * n4:v6_at],
        v6_starts=_starts("Q", body[v6_at:v6_at + 8 * n6]), v6_countries=body[v6_at + 8 * n6:],
    )
    if max(max(table.v4_countries), max(table.v6_countries)) >= len(table.countries):
        raise ValueError("a range names a country that is not listed")
    return table


@lru_cache(maxsize=2)
def _load(path: str) -> Optional[CountryTable]:
    try:
        table = decode(Path(path).read_bytes())
    except Exception as exc:  # no table: no country, never an error for the visitor
        logger.warning("Country table unavailable (%s: %s); no country is detected", path, type(exc).__name__)
        return None
    logger.info("Country table of %s loaded: %d IPv4 and %d IPv6 ranges",
                table.retrieved, len(table.v4_starts), len(table.v6_starts))
    return table


def country_table() -> Optional[CountryTable]:
    from src.config.settings import settings
    return _load(str(settings.ip_countries_path or DEFAULT_PATH))


def reset_country_table() -> None:
    """Forget the loaded table (tests)."""
    _load.cache_clear()


def country_of(address: str) -> Optional[str]:
    table = country_table()
    return table.country_of(address) if table else None


def country_name(code: str) -> str:
    """English name; an unknown code is its own name."""
    return COUNTRY_NAMES.get(code, code)


# ISO 3166-1 short names, plus XK, which the table also uses.
COUNTRY_NAMES = dict(entry.split("=", 1) for entry in """
AD=Andorra|AE=United Arab Emirates|AF=Afghanistan|AG=Antigua and Barbuda|AI=Anguilla|AL=Albania|AM=Armenia|AO=Angola
AQ=Antarctica|AR=Argentina|AS=American Samoa|AT=Austria|AU=Australia|AW=Aruba|AX=Åland Islands|AZ=Azerbaijan
BA=Bosnia and Herzegovina|BB=Barbados|BD=Bangladesh|BE=Belgium|BF=Burkina Faso|BG=Bulgaria|BH=Bahrain|BI=Burundi|BJ=Benin
BL=Saint Barthélemy|BM=Bermuda|BN=Brunei|BO=Bolivia|BQ=Caribbean Netherlands|BR=Brazil|BS=Bahamas|BT=Bhutan
BV=Bouvet Island|BW=Botswana|BY=Belarus|BZ=Belize|CA=Canada|CC=Cocos (Keeling) Islands|CD=Democratic Republic of the Congo
CF=Central African Republic|CG=Republic of the Congo|CH=Switzerland|CI=Côte d'Ivoire|CK=Cook Islands|CL=Chile|CM=Cameroon
CN=China|CO=Colombia|CR=Costa Rica|CU=Cuba|CV=Cabo Verde|CW=Curaçao|CX=Christmas Island|CY=Cyprus|CZ=Czechia|DE=Germany
DJ=Djibouti|DK=Denmark|DM=Dominica|DO=Dominican Republic|DZ=Algeria|EC=Ecuador|EE=Estonia|EG=Egypt|EH=Western Sahara
ER=Eritrea|ES=Spain|ET=Ethiopia|FI=Finland|FJ=Fiji|FK=Falkland Islands|FM=Micronesia|FO=Faroe Islands|FR=France|GA=Gabon
GB=United Kingdom|GD=Grenada|GE=Georgia|GF=French Guiana|GG=Guernsey|GH=Ghana|GI=Gibraltar|GL=Greenland|GM=Gambia|GN=Guinea
GP=Guadeloupe|GQ=Equatorial Guinea|GR=Greece|GS=South Georgia and the South Sandwich Islands|GT=Guatemala|GU=Guam
GW=Guinea-Bissau|GY=Guyana|HK=Hong Kong|HM=Heard Island and McDonald Islands|HN=Honduras|HR=Croatia|HT=Haiti|HU=Hungary
ID=Indonesia|IE=Ireland|IL=Israel|IM=Isle of Man|IN=India|IO=British Indian Ocean Territory|IQ=Iraq|IR=Iran|IS=Iceland
IT=Italy|JE=Jersey|JM=Jamaica|JO=Jordan|JP=Japan|KE=Kenya|KG=Kyrgyzstan|KH=Cambodia|KI=Kiribati|KM=Comoros
KN=Saint Kitts and Nevis|KP=North Korea|KR=South Korea|KW=Kuwait|KY=Cayman Islands|KZ=Kazakhstan|LA=Laos|LB=Lebanon
LC=Saint Lucia|LI=Liechtenstein|LK=Sri Lanka|LR=Liberia|LS=Lesotho|LT=Lithuania|LU=Luxembourg|LV=Latvia|LY=Libya|MA=Morocco
MC=Monaco|MD=Moldova|ME=Montenegro|MF=Saint Martin|MG=Madagascar|MH=Marshall Islands|MK=North Macedonia|ML=Mali|MM=Myanmar
MN=Mongolia|MO=Macao|MP=Northern Mariana Islands|MQ=Martinique|MR=Mauritania|MS=Montserrat|MT=Malta|MU=Mauritius|MV=Maldives
MW=Malawi|MX=Mexico|MY=Malaysia|MZ=Mozambique|NA=Namibia|NC=New Caledonia|NE=Niger|NF=Norfolk Island|NG=Nigeria|NI=Nicaragua
NL=Netherlands|NO=Norway|NP=Nepal|NR=Nauru|NU=Niue|NZ=New Zealand|OM=Oman|PA=Panama|PE=Peru|PF=French Polynesia
PG=Papua New Guinea|PH=Philippines|PK=Pakistan|PL=Poland|PM=Saint Pierre and Miquelon|PN=Pitcairn Islands|PR=Puerto Rico
PS=Palestine|PT=Portugal|PW=Palau|PY=Paraguay|QA=Qatar|RE=Réunion|RO=Romania|RS=Serbia|RU=Russia|RW=Rwanda|SA=Saudi Arabia
SB=Solomon Islands|SC=Seychelles|SD=Sudan|SE=Sweden|SG=Singapore|SH=Saint Helena, Ascension and Tristan da Cunha|SI=Slovenia
SJ=Svalbard and Jan Mayen|SK=Slovakia|SL=Sierra Leone|SM=San Marino|SN=Senegal|SO=Somalia|SR=Suriname|SS=South Sudan
ST=São Tomé and Príncipe|SV=El Salvador|SX=Sint Maarten|SY=Syria|SZ=Eswatini|TC=Turks and Caicos Islands|TD=Chad
TF=French Southern Territories|TG=Togo|TH=Thailand|TJ=Tajikistan|TK=Tokelau|TL=Timor-Leste|TM=Turkmenistan|TN=Tunisia
TO=Tonga|TR=Türkiye|TT=Trinidad and Tobago|TV=Tuvalu|TW=Taiwan|TZ=Tanzania|UA=Ukraine|UG=Uganda
UM=United States Minor Outlying Islands|US=United States|UY=Uruguay|UZ=Uzbekistan|VA=Vatican City
VC=Saint Vincent and the Grenadines|VE=Venezuela|VG=British Virgin Islands|VI=U.S. Virgin Islands|VN=Vietnam|VU=Vanuatu
WF=Wallis and Futuna|WS=Samoa|XK=Kosovo|YE=Yemen|YT=Mayotte|ZA=South Africa|ZM=Zambia|ZW=Zimbabwe
""".replace("\n", "|").strip("|").split("|"))
