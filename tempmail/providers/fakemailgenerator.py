# -*- coding: utf-8 -*-
"""
════════════════════════════════════════════════════════════════════════════════
📬 FakeMailGenerator Provider (fakemailgenerator.com) — 100% Pure REST/HTML
════════════════════════════════════════════════════════════════════════════════
Long-standing, highly stable disposable email service supporting 9 top-level domains:
  - armyspy.com, cuvox.de, dayrep.com, einrot.com, fleckens.hu,
  - gustr.com, jourrapide.com, superrito.com, teleworm.us
Features:
  - Instant On-The-Fly catch-all mailbox provisioning (Zero Network Requests).
  - High-deliverability corporate/personal style domains.
  - Pure HTTP Polling: Zero Cloudflare challenges, Zero cookies, Zero tokens.
"""

import re
import time
import requests
from bs4 import BeautifulSoup
from typing import Optional, List, Dict, Any
from core.base import BaseTempMailProvider, TempEmail, TempMessage
from core.fingerprint import get_dynamic_headers


class FakeMailGeneratorProvider(BaseTempMailProvider):
    PROVIDER_NAME = "fakemailgenerator"
    BASE_URL = "https://www.fakemailgenerator.com"

    DOMAINS = [
        "armyspy.com",
        "cuvox.de",
        "dayrep.com",
        "einrot.com",
        "fleckens.hu",
        "gustr.com",
        "jourrapide.com",
        "superrito.com",
        "teleworm.us"
    ]

    def __init__(self):
        self.session = requests.Session()
        self.headers = get_dynamic_headers({
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
            "Referer": f"{self.BASE_URL}/",
            "Upgrade-Insecure-Requests": "1"
        })
        self.session.headers.update(self.headers)

    def get_domains(self) -> List[str]:
        """Return all 9 supported domains."""
        return list(self.DOMAINS)

    def create_email(self, domain: Optional[str] = None) -> TempEmail:
        """
        Instant On-The-Fly catch-all creation (Zero Network Requests).
        Generates clean username on chosen domain.
        """
        chosen_dom = domain.lower().strip() if (domain and domain.lower().strip() in self.DOMAINS) else self.DOMAINS[0]
        username = self.random_username(10)
        address = f"{username}@{chosen_dom}"

        return TempEmail(
            address=address,
            provider=self.PROVIDER_NAME,
            token=address,
            meta={
                "domain": chosen_dom,
                "username": username,
                "provider": self.PROVIDER_NAME
            }
        )

    def get_messages(self, email: TempEmail | str) -> List[TempMessage]:
        """
        Fetch all messages for the specified email address via GET /inbox/{domain}/{username}/.
        Fetches full HTML body via /email/{domain}/{username}/message-{mid}/.
        """
        addr = email.address if isinstance(email, TempEmail) else str(email).strip()
        if "@" not in addr:
            return []

        username, domain = addr.split("@", 1)
        username = username.strip().lower()
        domain = domain.strip().lower()

        url = f"{self.BASE_URL}/inbox/{domain}/{username}/"

        try:
            r = self.session.get(url, timeout=10)
            if r.status_code != 200:
                return []

            soup = BeautifulSoup(r.text, "html.parser")
            email_list = soup.find("ul", id="email-list")
            if not email_list:
                return []

            messages: List[TempMessage] = []
            items = email_list.find_all("li")

            for li in items:
                a_tag = li.find("a")
                if not a_tag:
                    continue

                href = a_tag.get("href", "")
                mid_match = re.search(r'message-(\d+)', href)
                mid = mid_match.group(1) if mid_match else href

                cols = a_tag.find_all("div", class_=re.compile(r'col-'))
                sender = cols[0].get_text(strip=True) if len(cols) > 0 else ""
                subject = cols[1].get_text(strip=True) if len(cols) > 1 else ""

                # Fetch full HTML body if mid is found
                body_html = ""
                body_text = ""
                if mid_match:
                    body_url = f"{self.BASE_URL}/email/{domain}/{username}/message-{mid}/"
                    try:
                        b_res = self.session.get(body_url, timeout=6)
                        if b_res.status_code == 200:
                            body_html = b_res.text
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
                    subject=subject,
                    preview=subject,
                    body_text=body_text,
                    body_html=body_html,
                    verification_link=verif_link,
                    raw={"href": href, "mid": mid, "sender": sender, "subject": subject}
                ))

            return messages
        except Exception:
            return []
