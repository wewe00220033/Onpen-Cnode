# -*- coding: utf-8 -*-
"""
════════════════════════════════════════════════════════════════════════════════
📬 XeraMail Provider (xeramail.com) — Pure REST API
════════════════════════════════════════════════════════════════════════════════
Modern disposable email platform built on Next.js supporting:
- Domains: *.phuturemail.com, *.xeramail.com, *.emailfutureme.com
- Web Architecture:
  * Creation: POST /api/emails/generate with domain & expirationMinutes.
    (Requires Cloudflare Turnstile on web tier). Returns address, alias, secret.
  * Message Polling: GET /api/emails/{address} with header 'x-email-secret: {secret}'.
    100% Pure REST HTTP: Zero cookies, zero browser, returns plain text body & HTML.
- Official API v1:
  * Base URL: https://xeramail.com/api/v1
  * Authorization: Bearer xmail_live_...
  * Endpoints: POST /api/v1/inboxes, GET /api/v1/inboxes/{address}/messages
"""

import os
import re
import urllib.parse
import requests
from typing import Optional, List, Dict, Any
from core.base import BaseTempMailProvider, TempEmail, TempMessage
from core.fingerprint import get_dynamic_headers


class XeraMailProvider(BaseTempMailProvider):
    PROVIDER_NAME = "xeramail"
    BASE_URL = "https://xeramail.com"
    DOMAINS = ["phuturemail.com", "xeramail.com", "emailfutureme.com"]

    def __init__(self, api_key: Optional[str] = None):
        self.session = requests.Session()
        self.api_key = api_key or os.getenv("XERAMAIL_API_KEY")
        self.headers = get_dynamic_headers({
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
            "Origin": "https://xeramail.com",
            "Referer": "https://xeramail.com/",
        })
        if self.api_key:
            self.headers["Authorization"] = f"Bearer {self.api_key}"

        self.session.headers.update(self.headers)
        self.secrets_cache: Dict[str, str] = {}

    def get_domains(self) -> List[str]:
        """Return supported domains."""
        return list(self.DOMAINS)

    def create_email(
        self,
        domain: Optional[str] = None,
        turnstile_token: Optional[str] = None,
        expiration_minutes: int = 1440
    ) -> TempEmail:
        """
        Create a new temporary email on XeraMail.
        - If api_key is configured: uses official POST /api/v1/inboxes.
        - Otherwise: uses web POST /api/emails/generate (requires turnstile_token).
        """
        selected_domain = domain if domain in self.DOMAINS else self.DOMAINS[0]

        # 1. Mode A: Official API v1 (if api_key provided)
        if self.api_key:
            url = f"{self.BASE_URL}/api/v1/inboxes"
            body = {
                "domain": selected_domain,
                "expirationMinutes": expiration_minutes
            }
            try:
                r = self.session.post(url, json=body, timeout=10)
                r.raise_for_status()
                data = r.json()
                inbox = data.get("inbox", data)
                address = inbox.get("address")
                token = inbox.get("id", "")

                return TempEmail(
                    address=address,
                    provider=self.PROVIDER_NAME,
                    token=token,
                    meta={
                        "domain": selected_domain,
                        "provider": self.PROVIDER_NAME,
                        "mode": "v1_api"
                    },
                    raw=data
                )
            except Exception as e:
                raise RuntimeError(f"Failed to create inbox on XeraMail v1 API: {e}")

        # 2. Mode B: Web API generate
        url = f"{self.BASE_URL}/api/emails/generate"
        body = {
            "domain": selected_domain,
            "expirationMinutes": expiration_minutes,
            "turnstileToken": turnstile_token or ""
        }

        try:
            r = self.session.post(url, json=body, timeout=10)
            if r.status_code == 200:
                data = r.json()
                email_info = data.get("email", {})
                address = email_info.get("address")
                secret = email_info.get("secret", "")
                alias = email_info.get("alias", "")

                if not address:
                    raise RuntimeError(f"Unexpected response format from XeraMail: {data}")

                self.secrets_cache[address] = secret

                return TempEmail(
                    address=address,
                    provider=self.PROVIDER_NAME,
                    token=secret,
                    meta={
                        "secret": secret,
                        "alias": alias,
                        "domain": selected_domain,
                        "provider": self.PROVIDER_NAME,
                        "mode": "web"
                    },
                    raw=data
                )
            elif r.status_code in (400, 403):
                err = r.json().get("error", r.text) if "application/json" in r.headers.get("Content-Type", "") else r.text
                raise PermissionError(
                    f"[XeraMail Protection] {err}. "
                    "XeraMail web generation requires a Cloudflare Turnstile token "
                    "(pass turnstile_token='...') or an official API Key (XERAMAIL_API_KEY)."
                )
            else:
                r.raise_for_status()
                raise RuntimeError(f"Creation failed with status: {r.status_code}")

        except Exception as e:
            if isinstance(e, PermissionError):
                raise
            raise RuntimeError(f"Failed to create email on XeraMail: {e}")

    def get_messages(self, email: TempEmail | str) -> List[TempMessage]:
        """
        Fetch all messages for the specified email.
        - If api_key: uses GET /api/v1/inboxes/{address}/messages.
        - Web endpoint: uses GET /api/emails/{address} with header 'x-email-secret: {secret}'.
        Works 100% pure requests with plain text body and HTML.
        """
        addr = email.address if isinstance(email, TempEmail) else str(email).strip()
        encoded_addr = urllib.parse.quote(addr)

        # 1. Mode A: Official API v1
        if self.api_key:
            url = f"{self.BASE_URL}/api/v1/inboxes/{encoded_addr}/messages"
            try:
                r = self.session.get(url, timeout=10)
                if r.status_code != 200:
                    return []
                data = r.json()
                items = data.get("messages", [])
                return self._parse_messages(items)
            except Exception:
                return []

        # 2. Mode B: Web API
        secret = ""
        if isinstance(email, TempEmail) and email.token:
            secret = email.token
        elif addr in self.secrets_cache:
            secret = self.secrets_cache[addr]

        url = f"{self.BASE_URL}/api/emails/{encoded_addr}"
        headers = dict(self.headers)
        if secret:
            headers["x-email-secret"] = secret

        try:
            r = self.session.get(url, headers=headers, timeout=10)
            if r.status_code != 200:
                return []

            data = r.json()
            email_data = data.get("email", {})
            items = email_data.get("messages", [])
            return self._parse_messages(items)
        except Exception:
            return []

    def _parse_messages(self, items: List[Dict[str, Any]]) -> List[TempMessage]:
        messages: List[TempMessage] = []
        for item in items:
            mid = str(item.get("id", ""))
            sender = item.get("fromAddress", item.get("from", ""))
            subj = item.get("subject", "")
            body_text = item.get("bodyText", "")
            body_html = item.get("bodyHtml", "")

            # If body is dictionary with iv/tag/data, skip encrypted preview or keep empty
            if isinstance(body_text, dict):
                body_text = ""
            if isinstance(body_html, dict):
                body_html = ""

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
