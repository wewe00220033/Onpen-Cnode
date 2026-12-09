# -*- coding: utf-8 -*-
"""
════════════════════════════════════════════════════════════════════════════════
🛡️ Dynamic Browser Fingerprint & IP Generator
════════════════════════════════════════════════════════════════════════════════
Generates realistic, dynamic browser fingerprints, User-Agents, and public IPs
on every single request to prevent tracking, fingerprint bans, and static anchor locks.
"""

import random
from typing import Dict, Any, Tuple

# Pre-compiled pools of modern browsers
_CHROME_VERSIONS = ["122.0.6261.94", "123.0.6312.86", "124.0.6367.78", "125.0.6422.60", "126.0.6478.55", "127.0.6533.72", "128.0.6613.84"]
_WINDOWS_NT = ["10.0; Win64; x64"]
_MACOS_VERSIONS = ["10_15_7", "11_6_8", "12_6_3", "13_5_2", "14_4_1"]
_ANDROID_VERSIONS = ["11; K", "12; K", "13; K", "14; K"]

_RESOLUTIONS = [
    (1920, 1080), (1366, 768), (1440, 900), (1536, 864),
    (2560, 1440), (1600, 900), (1280, 720)
]

_LOCALES = [
    ("en-US", "en;q=0.9", "US", "IAD"),
    ("en-GB", "en;q=0.8", "GB", "LHR"),
    ("de-DE", "de;q=0.9,en;q=0.8", "DE", "FRA"),
    ("fr-FR", "fr;q=0.9,en;q=0.8", "FR", "CDG"),
    ("ar-EG", "ar;q=0.9,en-US;q=0.8,en;q=0.7", "EG", "CAI"),
    ("nl-NL", "nl;q=0.9,en;q=0.8", "NL", "AMS"),
    ("es-ES", "es;q=0.9,en;q=0.8", "ES", "MAD"),
]


def random_public_ip() -> str:
    """Generate a realistic random public IPv4 address (excluding private/reserved blocks)."""
    while True:
        first = random.randint(11, 220)
        # Avoid private ranges
        if first in (127, 10, 172, 192, 100, 169):
            continue
        return f"{first}.{random.randint(1, 254)}.{random.randint(1, 254)}.{random.randint(1, 254)}"


def get_dynamic_user_agent(device: str = "desktop") -> str:
    """Generate a fresh, modern User-Agent string."""
    ver = random.choice(_CHROME_VERSIONS)
    major = ver.split(".")[0]

    if device == "mobile":
        android_ver = random.choice(_ANDROID_VERSIONS)
        return f"Mozilla/5.0 (Linux; Android {android_ver}) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{ver} Mobile Safari/537.36"

    # Desktop (Windows default, occasional Mac)
    if random.random() < 0.8:
        win = random.choice(_WINDOWS_NT)
        return f"Mozilla/5.0 (Windows NT {win}) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{ver} Safari/537.36"
    else:
        mac = random.choice(_MACOS_VERSIONS)
        return f"Mozilla/5.0 (Macintosh; Intel Mac OS X {mac}) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{ver} Safari/537.36"


def get_dynamic_headers(extra_headers: Dict[str, str] = None, device: str = "desktop") -> Dict[str, str]:
    """Generate dynamic HTTP request headers with variable locales and Chrome sec-ch-ua."""
    ua = get_dynamic_user_agent(device=device)
    locale_tuple = random.choice(_LOCALES)
    lang = f"{locale_tuple[0]},{locale_tuple[1]}"
    
    major = "124"
    if "Chrome/" in ua:
        try:
            major = ua.split("Chrome/")[1].split(".")[0]
        except Exception:
            major = "124"

    headers = {
        "User-Agent": ua,
        "Accept-Language": lang,
        "Accept": "*/*",
        "Sec-Ch-Ua": f'"Chromium";v="{major}", "Google Chrome";v="{major}", "Not-A.Brand";v="99"',
        "Sec-Ch-Ua-Mobile": "?1" if device == "mobile" else "?0",
        "Sec-Ch-Ua-Platform": '"Android"' if device == "mobile" else ('"macOS"' if "Macintosh" in ua else '"Windows"'),
    }
    if extra_headers:
        headers.update(extra_headers)
    return headers


def get_dynamic_fingerprint_components() -> Dict[str, Any]:
    """Generate a complete simulated client fingerprint (screen, network, navigator)."""
    ip = random_public_ip()
    loc_info = random.choice(_LOCALES)
    res = random.choice(_RESOLUTIONS)
    ua = get_dynamic_user_agent(device="desktop")
    platform = "MacIntel" if "Macintosh" in ua else "Win32"

    return {
        "network": {
            "ip": ip,
            "loc": loc_info[2],
            "colo": loc_info[3]
        },
        "screen": {
            "width": res[0],
            "height": res[1]
        },
        "navigator": {
            "userAgent": ua,
            "platform": platform
        }
    }
