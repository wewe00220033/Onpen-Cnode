# -*- coding: utf-8 -*-
"""
════════════════════════════════════════════════════════════════════════════════
📬 Driftz Provider (driftz.net) — 100% Pure REST API
════════════════════════════════════════════════════════════════════════════════
High-speed disposable email platform supporting over 24+ diverse domains.
Features Dual-Mode Operation:
  1. Dedicated Expiring Temp Mailboxes (via POST /temp/generate on bbjbinin.mn & manornewtech.org)
  2. Instant On-Demand Catch-All Mailboxes across 22+ public domains (driftz.net, 2thth.com, etc.)
Pure HTTP REST API: Zero Cloudflare challenges, Zero Cookies, Zero Auth Tokens.
"""

import re
import time
import requests
from typing import Optional, List, Dict, Any
from core.base import BaseTempMailProvider, TempEmail, TempMessage
from core.fingerprint import get_dynamic_headers


class DriftzProvider(BaseTempMailProvider):
    PROVIDER_NAME = "driftz"
    BASE_URL = "https://api.driftz.net"

    TEMP_DOMAINS = ["bbjbinin.mn", "manornewtech.org"]
    PUBLIC_DOMAINS = [
        "driftz.net", "2thth.com", "aksngmail.com", "deislerlive.com", "disbs.com",
        "dryddtyioo.com", "eisenlog.com", "gmreeeddd.com", "gtgidhi.com", "hacktivc.com",
        "kshcid.com", "lymiddleeast.com", "olyanfood.com", "ougoods.com", "xnxjdjd.com",
        "yasdsgar.com", "guns.lat", "kuruptd.ink", "lansd.org", "lifetalk.us", "vwh.sh", "z44d.pro"
    ]

    def __init__(self):
        self.session = requests.Session()
        self.headers = get_dynamic_headers({
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
            "Origin": "https://driftz.net",
            "Referer": "https://driftz.net/",
        })
        self.session.headers.update(self.headers)
        self._all_domains_cache: Optional[List[str]] = None

    def get_domains(self) -> List[str]:
        """Fetch live domain list from API or fallback to cached static list."""
        if self._all_domains_cache:
            return self._all_domains_cache

        try:
            r = self.session.get(f"{self.BASE_URL}/domains", timeout=6)
            if r.status_code == 200:
                res = r.json().get("result", {})
                pub = res.get("public", [])
                tmp = res.get("temp", [])
                combined = list(set(tmp + pub))
                if combined:
                    self._all_domains_cache = sorted(combined)
                    return self._all_domains_cache
        except Exception:
            pass

        return list(sorted(set(self.TEMP_DOMAINS + self.PUBLIC_DOMAINS)))

    def create_email(self, domain: Optional[str] = None) -> TempEmail:
        """
        Create a new temporary email address.
        - If domain is specified and in public domains: Instant On-Demand Catch-All (Zero Network).
        - If domain is in temp domains or omitted: Dedicated expiring mailbox via POST /temp/generate.
        """
        chosen_dom = domain.lower().strip() if domain else None

        # 1. If explicitly requesting a public domain (Catch-All mode)
        if chosen_dom and chosen_dom not in self.TEMP_DOMAINS:
            username = self.random_username(12)
            address = f"{username}@{chosen_dom}"
            return TempEmail(
                address=address,
                provider=self.PROVIDER_NAME,
                token=address,
                meta={
                    "domain": chosen_dom,
                    "mode": "public_catchall",
                    "provider": self.PROVIDER_NAME
                }
            )

        # 2. Temp disposable email via POST /temp/generate
        try:
            r = self.session.post(f"{self.BASE_URL}/temp/generate", json={}, timeout=10)
            if r.status_code == 200:
                resp_json = r.json()
                if resp_json.get("success"):
                    data = resp_json.get("result", {})
                    addr = data.get("address")
                    expires_at = data.get("expiresAt")
                    dom = addr.split("@")[-1] if "@" in addr else self.TEMP_DOMAINS[0]
                    return TempEmail(
                        address=addr,
                        provider=self.PROVIDER_NAME,
                        token=addr,
                        meta={
                            "domain": dom,
                            "expiresAt": expires_at,
                            "mode": "temp_disposable",
                            "provider": self.PROVIDER_NAME
                        }
                    )
        except Exception:
            pass

        # 3. Fallback to public domain Catch-All if generate endpoint fails
        dom = chosen_dom or self.PUBLIC_DOMAINS[0]
        address = f"{self.random_username(12)}@{dom}"
        return TempEmail(
            address=address,
            provider=self.PROVIDER_NAME,
            token=address,
            meta={
                "domain": dom,
                "mode": "fallback_public",
                "provider": self.PROVIDER_NAME
            }
        )

    def get_messages(self, email: TempEmail | str) -> List[TempMessage]:
        """
        Fetch all messages for the specified email address.
        Routes to /temp/{addr} for temp domains or /emails/{addr} for public domains.
        Fetches full HTML body via /inbox/{id}.
        """
        addr = email.address if isinstance(email, TempEmail) else str(email).strip()
        dom = addr.split("@")[-1].lower() if "@" in addr else ""

        # Route dynamically based on domain category
        if dom in self.TEMP_DOMAINS:
            url = f"{self.BASE_URL}/temp/{addr}?limit=15"
        else:
            url = f"{self.BASE_URL}/emails/{addr}?limit=15"

        try:
            r = self.session.get(url, timeout=10)
            if r.status_code != 200:
                return []
            data = r.json()
            items = data.get("result", {}).get("items", [])
            if not isinstance(items, list):
                return []

            messages: List[TempMessage] = []
            for item in items:
                mid = str(item.get("id", ""))
                subj = item.get("subject", "")
                sender = item.get("fromAddress", "")

                body_html = ""
                body_text = ""
                try:
                    m_res = self.session.get(f"{self.BASE_URL}/inbox/{mid}", timeout=6)
                    if m_res.status_code == 200:
                        body_html = m_res.json().get("result", {}).get("htmlContent", "")
                        body_text = re.sub(r'<[^>]+>', ' ', body_html).strip()
                except Exception:
                    pass

                # Extract verification link
                verif_link = None
                link_m = re.search(r'https?://[^\s"\'<>\\]+', f"{body_html} {body_text}")
                if link_m:
                    verif_link = link_m.group(0)

                messages.append(TempMessage(
                    id=mid,
                    sender=sender,
                    subject=subj,
                    preview=subj,
                    body_text=body_text,
                    body_html=body_html,
                    verification_link=verif_link,
                    raw=item
                ))

            return messages
        except Exception:
            return []
