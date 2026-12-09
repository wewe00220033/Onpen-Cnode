# -*- coding: utf-8 -*-
"""
================================================================================
22.do Provider - 100% Pure Requests (Zero Browser Automation)
================================================================================
Pure-HTTP temporary Gmail/Googlemail alias provider backed by https://22.do:
1. Provisions Dot-Gmail / Googlemail addresses (excludes plus-only aliases).
2. Dynamically requests and refreshes 24h JWT tokens via /action/mailbox/applyToken.
3. Automatically rotates UUID on auth failure or expiry (SRE resilience).
4. Reads full message HTML/text via /content/{id} -> iframe/viewId -> /view/{id}.
5. Disposes mailboxes via /action/mailbox/delete.
"""

import html as html_lib
import re
import time
import uuid
from typing import Any, Dict, List, Optional

import requests

try:
    from bs4 import BeautifulSoup
except ImportError:
    BeautifulSoup = None

from core.base import BaseTempMailProvider, TempEmail, TempMessage

_URL_RE = re.compile(r'https?://[^\s"\'<>\\]+')


class Do22Provider(BaseTempMailProvider):
    PROVIDER_NAME = "do22"
    SUPPORTS_GMAIL_ALIASES = True
    SUPPORTS_OUTLOOK_ALIASES = False

    BASE_URL = "https://22.do"

    def __init__(self):
        self.uuid = uuid.uuid4().hex
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
            "Origin": self.BASE_URL,
            "Referer": f"{self.BASE_URL}/",
        })
        self._tokens: Dict[str, Dict[str, Any]] = {}
        self._last_email: Optional[str] = None

    def get_domains(self) -> List[str]:
        """Return Gmail alias domains supported by 22.do."""
        return ["gmail.com", "googlemail.com"]

    @staticmethod
    def is_valid_dot_gmail(email: str) -> bool:
        """
        Validate that `email` uses gmail.com/googlemail.com and contains at
        least one dot in the base local-part before any '+' suffix.
        """
        if not email or "@" not in email:
            return False
        user_part, domain_part = email.lower().split("@", 1)
        if domain_part not in ("gmail.com", "googlemail.com"):
            return False
        base_account = user_part.split("+")[0]
        return "." in base_account

    def _rotate_uuid(self) -> str:
        """Rotate client UUID for fresh token issuance."""
        self.uuid = uuid.uuid4().hex
        return self.uuid

    def _request_token(self, clean_email: str) -> Dict[str, Any]:
        """Call /action/mailbox/applyToken with current UUID and return token info."""
        url = f"{self.BASE_URL}/action/mailbox/applyToken"
        payload = {"email": clean_email, "uuid": self.uuid}
        r = self.session.post(url, json=payload, timeout=12)
        if r.status_code != 200:
            raise RuntimeError(f"22.do applyToken HTTP {r.status_code}")
        res = r.json()
        if not res.get("status"):
            raise RuntimeError(f"22.do applyToken failed: {res.get('msg')}")
        data = res.get("data", {})
        token = data.get("token")
        if not token:
            raise RuntimeError("22.do applyToken returned empty token")
        exp = data.get("expireTime", int(time.time() + 86400))
        entry = {"token": token, "expire_time": exp, "uuid": self.uuid}
        self._tokens[clean_email] = entry
        return entry

    def _ensure_token(self, email: str, force_refresh: bool = False) -> str:
        """Return a valid cached JWT or request/rotate UUID to mint a fresh one."""
        clean_email = email.lower().strip()
        now = time.time()

        cached = self._tokens.get(clean_email)
        if not force_refresh and cached and now < cached.get("expire_time", 0) - 60:
            return cached["token"]

        try:
            return self._request_token(clean_email)["token"]
        except Exception:
            self._rotate_uuid()
            return self._request_token(clean_email)["token"]

    @staticmethod
    def _strip_html(raw_html: str) -> str:
        if not raw_html:
            return ""
        if BeautifulSoup is not None:
            return BeautifulSoup(raw_html, "html.parser").get_text(separator="\n")
        cleaned = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw_html, flags=re.S | re.I)
        cleaned = re.sub(r"<[^>]+>", "\n", cleaned)
        return html_lib.unescape(cleaned)

    def create_email(self, domain: Optional[str] = None, max_attempts: int = 40) -> TempEmail:
        """
        Provision a Dot-Gmail / Googlemail address via 22.do pure-HTTP API.
        Respects requested `domain` ('gmail.com' or 'googlemail.com') when given.
        """
        if domain and not self.supports_domain(domain):
            raise ValueError(f"Unsupported domain for 22.do: {domain}")

        wanted_domain: Optional[str] = None
        if domain:
            dom = domain.lower().strip().lstrip("@")
            wanted_domain = "googlemail.com" if "googlemail" in dom else "gmail.com"

        attempts = 0
        curr_email = self._last_email or ""

        while attempts < max_attempts:
            attempts += 1
            try:
                if attempts % 2 == 1 or not curr_email:
                    url = f"{self.BASE_URL}/action/mailbox/create"
                    payload = {"type": "random"}
                else:
                    url = f"{self.BASE_URL}/action/mailbox/change"
                    payload = {"email": curr_email}

                r = self.session.post(url, json=payload, timeout=10)
                if r.status_code != 200:
                    time.sleep(0.3)
                    continue

                res = r.json()
                if not res.get("status"):
                    time.sleep(0.3)
                    continue

                data = res.get("data", {})
                candidate = data.get("email") or ""
                cand_type = data.get("type", "")
                curr_email = candidate

                target_email = None
                if wanted_domain and "@" in candidate:
                    local_part = candidate.split("@", 1)[0]
                    rewritten = f"{local_part}@{wanted_domain}"
                    if self.is_valid_dot_gmail(rewritten):
                        target_email = rewritten
                elif self.is_valid_dot_gmail(candidate):
                    target_email = candidate
                elif cand_type == "gmail" and "@" in candidate:
                    alt_gmail = f"{candidate.split('@', 1)[0]}@gmail.com"
                    if self.is_valid_dot_gmail(alt_gmail):
                        target_email = alt_gmail

                if target_email:
                    self._last_email = target_email
                    token = self._ensure_token(target_email)
                    return TempEmail(
                        address=target_email,
                        provider=self.PROVIDER_NAME,
                        token=token,
                        code=token,
                        meta={
                            "uuid": self.uuid,
                            "type": cand_type,
                            "expire_time": self._tokens.get(target_email, {}).get("expire_time"),
                        },
                        raw=data,
                    )
            except Exception:
                pass
            time.sleep(0.3)

        raise RuntimeError(f"22.do: failed to create matching dot-gmail after {max_attempts} attempts")

    def _fetch_message_body(self, msg_id: str) -> tuple[str, str]:
        """Fetch full HTML and plain-text body via /content/{msg_id} -> view frame."""
        if not msg_id:
            return "", ""
        try:
            r1 = self.session.get(f"{self.BASE_URL}/content/{msg_id}", timeout=10)
            if r1.status_code != 200:
                return "", ""
            iframe_m = re.search(r'<iframe[^>]+src=["\']([^"\']+)["\']', r1.text)
            if iframe_m:
                view_url = iframe_m.group(1)
                if not view_url.startswith("http"):
                    view_url = f"{self.BASE_URL}{view_url}"
            else:
                v_id = re.search(r"viewId:\s*['\"]([^'\"]+)['\"]", r1.text)
                view_url = f"{self.BASE_URL}/view/{v_id.group(1)}" if v_id else ""

            if not view_url:
                return "", ""
            r2 = self.session.get(view_url, timeout=10)
            if r2.status_code != 200:
                return "", ""
            body_html = r2.text
            return body_html, self._strip_html(body_html)
        except Exception:
            return "", ""

    def get_messages(self, email: TempEmail | str) -> List[TempMessage]:
        """Fetch all messages in the 22.do mailbox for `email`."""
        target_email = email.address if isinstance(email, TempEmail) else str(email)
        try:
            token = self._ensure_token(target_email)
            url = f"{self.BASE_URL}/action/mailbox/message"
            headers = {"Authorization": f"Bearer {token}"}

            r = self.session.post(
                url,
                json={"email": target_email, "lastime": 0},
                headers=headers,
                timeout=12,
            )
            if r.status_code in (401, 403):
                token = self._ensure_token(target_email, force_refresh=True)
                headers["Authorization"] = f"Bearer {token}"
                r = self.session.post(
                    url,
                    json={"email": target_email, "lastime": 0},
                    headers=headers,
                    timeout=12,
                )

            if r.status_code != 200:
                return []

            res = r.json()
            if not res.get("status") or not res.get("data"):
                return []

            parsed_messages: List[TempMessage] = []
            for item in res.get("data", []):
                msg_id = str(item.get("messageId") or "")
                sender = item.get("from") or ""
                subject = item.get("subject") or ""
                timestamp = item.get("time")

                body_html, body_text = self._fetch_message_body(msg_id)
                links = _URL_RE.findall(f"{body_html} {body_text}")
                vlink = next(
                    (
                        l
                        for l in links
                        if any(k in l.lower() for k in ("verify", "confirm", "activate", "token", "magic-link"))
                    ),
                    links[0] if links else None,
                )

                parsed_messages.append(
                    TempMessage(
                        id=msg_id,
                        sender=sender,
                        subject=subject,
                        preview=subject,
                        body_text=body_text,
                        body_html=body_html,
                        timestamp=float(timestamp) if timestamp else time.time(),
                        verification_link=vlink,
                        raw=item,
                    )
                )
            return parsed_messages
        except Exception:
            return []

    def delete_email(self, email: TempEmail | str) -> bool:
        """Delete temporary 22.do mailbox after use."""
        target_email = email.address if isinstance(email, TempEmail) else str(email)
        try:
            self.session.post(
                f"{self.BASE_URL}/action/mailbox/delete",
                json={"email": target_email, "language": "en-US"},
                timeout=10,
            )
            self._tokens.pop(target_email.lower().strip(), None)
            return True
        except Exception:
            return False

