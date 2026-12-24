"""The country table (v1.99.6): src/services/ip_country.py and scripts/refresh_ip_countries.py."""
import asyncio
import hashlib
import importlib.util
import inspect
import logging
import socket
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from src.services import ip_country  # noqa: E402
from src.services.geolocation import GeolocationService  # noqa: E402

_spec = importlib.util.spec_from_file_location("refresh_ip_countries", project_root / "scripts" / "refresh_ip_countries.py")
refresh = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(refresh)

CSV = """1.0.0.0,1.0.0.255,AU
1.0.1.0,1.0.3.255,CN
1.0.8.0,1.0.8.255,AC
1.0.9.0,1.0.9.255,AN
2001:db8::,2001:db8:0:ffff:ffff:ffff:ffff:ffff,DE
2001:db8:1::,2001:db8:1:ffff:ffff:ffff:ffff:ffff,FR
2001:db8:3::,2001:db8:3::ff,JP
"""


@pytest.fixture(autouse=True)
def _fresh():
    ip_country.reset_country_table()
    yield
    ip_country.reset_country_table()


@pytest.fixture(scope="module")
def table():
    return ip_country.decode(ip_country.DEFAULT_PATH.read_bytes())


@pytest.fixture
def small():
    return ip_country.decode(ip_country.encode(*refresh.parse(CSV), "2026-12-24", "test", "none"))


class TestTable:
    @pytest.mark.parametrize("address,country", refresh.KNOWN.items())
    def test_long_standing_networks(self, table, address, country):
        assert table.country_of(address) == country

    def test_the_shipped_file_passes_its_own_checks(self, table):
        refresh.check(table)
        assert table.source == refresh.SOURCE and refresh.changed_pct(table, table, 1000) == 0
        assert len(table.retrieved) == 10
        assert ip_country.DEFAULT_PATH.stat().st_size < 1_000_000

    def test_every_country_has_a_name(self, table):
        assert set(table.countries) - {""} <= set(ip_country.COUNTRY_NAMES)
        assert ip_country.country_name("DE") == "Germany" and ip_country.country_name("ZZ") == "ZZ"

    @pytest.mark.parametrize("address,country", [
        ("1.0.0.0", "AU"), ("1.0.0.255", "AU"), ("1.0.1.0", "CN"), ("1.0.3.255", "CN"), ("1.0.4.0", None),
        ("0.255.255.255", None), ("255.255.255.255", None), ("1.0.8.9", "SH"), ("1.0.9.9", None),
        ("::ffff:1.0.2.3", "CN"), ("2001:db8::1", "DE"), ("2001:db8:1::1", "FR"), ("2001:db8:2::1", None),
        ("2001:db8:3::1", "JP"), ("2001:db7::", None), ("ffff::", None), ("testclient", None), ("", None),
    ])
    def test_edges(self, small, address, country):
        assert small.country_of(address) == country

    @pytest.mark.parametrize("private", ["10.0.0.1", "192.168.1.1", "203.0.113.7", "fd00::1"])
    def test_addresses_nobody_is_given_have_no_country(self, table, private):
        assert table.country_of(private) is None

    @pytest.mark.parametrize("damage", [lambda b: b[:-20], lambda b: b"", lambda b: b"not a table"])
    def test_a_damaged_file_means_no_country(self, tmp_path, monkeypatch, caplog, damage):
        path = tmp_path / "t.xz"
        path.write_bytes(damage(ip_country.DEFAULT_PATH.read_bytes()))
        monkeypatch.setattr("src.config.settings.settings.ip_countries_path", str(path))
        assert ip_country.country_of("8.8.8.8") is None and "Country table unavailable" in caplog.text

    def test_a_missing_file_means_no_country(self, tmp_path, monkeypatch):
        monkeypatch.setattr("src.config.settings.settings.ip_countries_path", str(tmp_path / "none"))
        assert ip_country.country_of("8.8.8.8") is None


class TestLookup:
    def test_nothing_is_sent_or_logged(self, caplog):
        def _no_network(*args, **kwargs):
            raise AssertionError("the lookup opened a connection")
        with patch.object(socket.socket, "connect", _no_network), patch.object(socket, "getaddrinfo", _no_network), \
                caplog.at_level(logging.DEBUG):
            ip_country.country_table()
            found = asyncio.run(_lookup("8.8.8.8"))
        assert found == {"country": "United States", "country_code": "US"}
        assert "8.8.8.8" not in caplog.text
        source = inspect.getsource(ip_country) + inspect.getsource(sys.modules[GeolocationService.__module__])
        assert "http://" not in source and "import httpx" not in source

    def test_private_and_unlisted(self):
        assert asyncio.run(_lookup("127.0.0.1")) == {"country": "Private Network", "country_code": "PRIVATE"}
        assert asyncio.run(_lookup("testclient")) is None


async def _lookup(address):
    return await GeolocationService.get_geolocation(address)


class TestRefresh:
    @pytest.mark.parametrize("text", ["1.0.0.0,1.0.0.255\n", "x,y,DE\n", "1.0.0.9,1.0.0.1,DE\n",
                                      "1.0.0.0,2001:db8::,DE\n", "1.0.0.0,1.0.0.9,DE\n1.0.0.5,1.0.0.20,FR\n"])
    def test_a_file_that_makes_no_sense_is_refused(self, text):
        with pytest.raises(refresh.RefreshError):
            refresh.parse(text)

    def test_many_unknown_countries_are_refused(self):
        rows = "".join(f"1.0.{i}.0,1.0.{i}.255,QQ\n" for i in range(refresh.MAX_UNKNOWN_ROWS + 1))
        with pytest.raises(refresh.RefreshError):
            refresh.parse(rows)

    def test_a_small_table_is_not_written(self, tmp_path, capsys):
        source, out = tmp_path / "in.csv", tmp_path / "out.xz"
        source.write_text(CSV)
        assert refresh.main(["--from-file", str(source), "--out", str(out), "--apply"]) == 0
        assert not out.exists() and "NOT refreshed" in capsys.readouterr().out

    @pytest.mark.parametrize("args,written", [(["--apply"], False), (["--apply", "--force"], True), (["--force"], False)])
    def test_a_large_change_needs_force(self, tmp_path, monkeypatch, args, written):
        monkeypatch.setattr(refresh, "check", lambda table: None)
        source, out = tmp_path / "in.csv", tmp_path / "out.xz"
        source.write_text(CSV)
        before = ip_country.DEFAULT_PATH.read_bytes()
        out.write_bytes(before)
        assert refresh.main(["--from-file", str(source), "--out", str(out), *args]) == 0
        assert (out.read_bytes() != before) is written

    def test_the_download_must_match_its_checksum(self, monkeypatch):
        data = CSV.encode()
        good = hashlib.sha256(data).hexdigest()
        for published, accepted in ((good + "  user-country.csv\n", True), ("0" * 64, False), ("", False)):
            monkeypatch.setattr(refresh, "_get", lambda url, limit: data if url == refresh.DATA_URL else published.encode())
            if accepted:
                assert refresh.download() == CSV
            else:
                with pytest.raises(refresh.RefreshError):
                    refresh.download()

    def test_only_https_is_fetched(self):
        with pytest.raises(refresh.RefreshError):
            refresh._get("http://example.com/x", 10)


def test_the_monthly_job_opens_a_pull_request():
    text = (project_root / ".github" / "workflows" / "refresh-ip-countries.yml").read_text(encoding="utf-8")
    steps = ("refresh_ip_countries.py --apply", "pytest tests/test_ip_country.py", "gh pr create")
    assert [text.index(s) for s in steps] == sorted(text.index(s) for s in steps)
    assert "--base develop" in text and "gh pr merge" not in text
