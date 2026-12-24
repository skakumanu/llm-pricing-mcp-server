"""Geolocation and client tracking service."""
import logging
from typing import Optional, Dict

from user_agents import parse as parse_user_agent

from src.services.ip_country import country_name, country_of

logger = logging.getLogger(__name__)


class GeolocationService:
    """A visitor's country and browser, for currency and the visit counts."""

    @staticmethod
    def parse_user_agent(user_agent_string: Optional[str]) -> Dict[str, Optional[str]]:
        """
        Parse user agent string to extract browser and OS information.

        Args:
            user_agent_string: User-Agent header value

        Returns:
            Dictionary with browser, os, and device info
        """
        if not user_agent_string:
            return {
                "browser": None,
                "browser_version": None,
                "os": None,
                "os_version": None,
                "device_type": None,
            }

        try:
            ua = parse_user_agent(user_agent_string)

            # Determine device type
            device_type = "unknown"
            if ua.is_mobile:
                device_type = "mobile"
            elif ua.is_tablet:
                device_type = "tablet"
            elif ua.is_pc:
                device_type = "desktop"

            return {
                "browser": ua.browser.family if ua.browser else None,
                "browser_version": ua.browser.version_string if ua.browser else None,
                "os": ua.os.family if ua.os else None,
                "os_version": ua.os.version_string if ua.os else None,
                "device_type": device_type,
            }
        except Exception as e:
            logger.debug(f"Error parsing user agent: {e}")
            return {
                "browser": None,
                "browser_version": None,
                "os": None,
                "os_version": None,
                "device_type": None,
            }

    @staticmethod
    async def get_geolocation(ip_address: str) -> Optional[Dict[str, Optional[str]]]:
        """``{"country", "country_code"}`` for an address, or None when no country is listed for it.

        Answered from the table on this server (v1.99.6, ``ip_country.py``): the address is not sent,
        stored or logged.
        """
        if GeolocationService._is_private_ip(ip_address):
            return {"country": "Private Network", "country_code": "PRIVATE"}
        code = country_of(ip_address)
        return {"country": country_name(code), "country_code": code} if code else None

    @staticmethod
    def _is_private_ip(ip_address: str) -> bool:
        """Check if IP is private/local."""
        # Handle IPv4
        if ":" not in ip_address:  # Not IPv6
            try:
                parts = ip_address.split(".")
                if len(parts) == 4:
                    first_octet = int(parts[0])

                    # 10.x.x.x, 172.16-31.x.x, 192.168.x.x, 127.x.x.x
                    if first_octet == 10 or first_octet == 127:
                        return True
                    if first_octet == 172:
                        second = int(parts[1])
                        if 16 <= second <= 31:
                            return True
                    if first_octet == 192 and int(parts[1]) == 168:
                        return True
            except (ValueError, IndexError):
                pass

        # Handle IPv6
        if ip_address == "::1" or ip_address.startswith("fe80:"):
            return True

        return False
