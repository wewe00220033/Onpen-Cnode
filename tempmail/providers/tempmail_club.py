# -*- coding: utf-8 -*-
"""
════════════════════════════════════════════════════════════════════════════════
📬 TempMailClub Provider (temp-mail.club) — Android MAPI + Web Livewire
════════════════════════════════════════════════════════════════════════════════
Provides high deliverability *.mailings.live and klvibe.org domains.
Uses Android MAPI (/v2/emails/createEmailAndroid + /deleteByToken) and the
direct inbox API (/api/messages/{email}/{secret}) with Web Livewire fallback.
"""

import html
import json
import random
import re
import string
from typing import List, Optional

import requests

from core.base import BaseTempMailProvider, TempEmail, TempMessage, html_to_text


class TempMailClubProvider(BaseTempMailProvider):
    PROVIDER_NAME = "tempmailclub"

    DEFAULT_DOMAINS = ["rc.mailings.live", "kjh.mailings.live", "klvibe.org"]
    DEFAULT_MAPI_TOKEN = (
        "eyJhbGciOiJIUzI1NiJ9.eyJhcHBVc2VySWQiOiJMUTlJREVOUVUyMTJOVFAyIiwiYW5kcm9pZElkIjoi"
        "MWRlMzFmYmQ3M2Q3ODY3MyIsInN1YiI6IjFkZTMxZmJkNzNkNzg2NzMiLCJpYXQiOjE3NzkwMzIwMTJ9."
        "0n6L9U6jAKNw70CPuM-_Oa7Rx5w5jfCJyuMP1Rs4Sq4"
    )
    DEFAULT_MAPI_KEY = "3b2f8c1d4e5a4c6b9f7e8a9b0c1d2e3a4c6b9f7e8af"
    INBOX_SECRET = "4tnHUEO8jVhqJv3mCSde"

    def get_domains(self) -> List[str]:
        return list(self.DEFAULT_DOMAINS)

    def __init__(self, mode: str = "mapi", mapi_token: Optional[str] = None):
        """
        mode: 'mapi' (default — Android MAPI + /api/messages) or 'web' (Livewire client).
        """
        from core.fingerprint import get_dynamic_headers

        self.mode = mode if mode in ("mapi", "web") else "mapi"
        self.session = requests.Session()
        self.web_headers = get_dynamic_headers({
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Origin": "https://temp-mail.club",
            "Referer": "https://temp-mail.club/",
        })
        self.mapi_token = mapi_token or self.DEFAULT_MAPI_TOKEN
        self.mapi_key = self.DEFAULT_MAPI_KEY
        self.mapi_base = "https://mapi.temp-mail.club"
        self.mapi_headers = {
            "User-Agent": "Temp-Mail-Provide/44 - Android Version: 12",
            "Accept-Encoding": "gzip",
            "token": self.mapi_token,
            "api_key": self.mapi_key,
        }

    def create_email(self, domain: Optional[str] = None) -> TempEmail:
        # Livewire web random endpoint cannot target a specific domain; route explicit domain to MAPI
        if self.mode == "web" and not domain:
            return self._create_email_web()
        return self._create_email_mapi(domain)

    def clear_old_emails(self) -> int:
        """Delete all persisted MAPI mailboxes tied to the active mapi_token."""
        deleted = 0
        try:
            resp = self.session.get(
                f"{self.mapi_base}/v2/emails/getAllEmailFromDb",
                headers=self.mapi_headers,
                timeout=12,
            )
            if resp.status_code == 200:
                data = resp.json()
                if data.get("status") == 200:
                    for item in data.get("data", []) or []:
                        addr = item.get("email")
                        if addr and self._delete_email_mapi(addr):
                            deleted += 1
        except Exception:
            pass
        return deleted

    def _clear_old_mapi_emails(self) -> bool:
        return self.clear_old_emails() > 0

    def _create_email_mapi(self, domain: Optional[str] = None) -> TempEmail:
        clean_dom = domain.lower().strip().lstrip("@") if domain else None
        candidates = [clean_dom] if clean_dom else random.sample(self.DEFAULT_DOMAINS, len(self.DEFAULT_DOMAINS))
        hdrs = {**self.mapi_headers, "content-type": "application/json; charset=UTF-8"}

        for chosen_domain in candidates:
            username = self.random_username(10)
            payload = {
                "domain": chosen_domain,
                "email": username,
                "token": self.mapi_token,
            }
            try:
                r_mail = self.session.post(
                    f"{self.mapi_base}/v2/emails/createEmailAndroid",
                    json=payload,
                    headers=hdrs,
                    timeout=12,
                )
                try:
                    res = r_mail.json()
                except Exception:
                    res = {}

                if r_mail.status_code == 403 or res.get("status") == 403:
                    self._clear_old_mapi_emails()
                    r_mail = self.session.post(
                        f"{self.mapi_base}/v2/emails/createEmailAndroid",
                        json=payload,
                        headers=hdrs,
                        timeout=12,
                    )
                    try:
                        res = r_mail.json()
                    except Exception:
                        res = {}

                if r_mail.status_code == 200 and res.get("status") == 200:
                    app_emails = res.get("data", {}).get("appEmails", [])
                    email_addr = app_emails[-1]["email"] if app_emails else f"{username}@{chosen_domain}"
                    return TempEmail(
                        address=email_addr,
                        provider=self.PROVIDER_NAME,
                        token=self.mapi_token,
                        meta={"token": self.mapi_token, "domain": chosen_domain, "mode": "mapi"},
                    )
            except Exception:
                continue

        # Fallback to web mode if MAPI is unreachable and no strict domain failure occurred
        return self._create_email_web()

    def _create_email_web(self) -> TempEmail:
        fake_ip = f"{random.randint(11, 190)}.{random.randint(1, 254)}.{random.randint(1, 254)}.{random.randint(1, 254)}"
        web_headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "X-Forwarded-For": fake_ip,
            "X-Real-IP": fake_ip,
            "Client-IP": fake_ip,
        }

        r = self.session.get("https://temp-mail.club/", headers=web_headers, timeout=15)
        if r.status_code != 200:
            raise RuntimeError(f"temp-mail.club web get failed: {r.status_code}")

        csrf_m = (
            re.search(r'name=["\']csrf-token["\']\s+content=["\']([^"\']+)["\']', r.text)
            or re.search(r'content=["\']([^"\']+)["\']\s+name=["\']csrf-token["\']', r.text)
        )
        csrf = csrf_m.group(1) if csrf_m else ""

        action_comp = None
        for m in re.findall(r'wire:initial-data=["\'](.*?)["\']', r.text):
            try:
                j = json.loads(html.unescape(m))
                if j.get("fingerprint", {}).get("name") == "frontend.actions":
                    action_comp = j
                    break
            except Exception:
                pass

        if not action_comp:
            raise RuntimeError("temp-mail.club web Livewire action component not found")

        lw_headers = {
            "Content-Type": "application/json",
            "X-CSRF-TOKEN": csrf,
            "X-Livewire": "true",
            "Origin": "https://temp-mail.club",
            "Referer": "https://temp-mail.club/",
            "Accept": "text/html, application/xhtml+xml",
            "X-Forwarded-For": fake_ip,
            "X-Real-IP": fake_ip,
            "Client-IP": fake_ip,
        }
        payload = {
            "fingerprint": action_comp["fingerprint"],
            "serverMemo": action_comp["serverMemo"],
            "updates": [
                {
                    "type": "callMethod",
                    "payload": {
                        "id": "".join(random.choices(string.ascii_lowercase + string.digits, k=6)),
                        "method": "random",
                        "params": [],
                    },
                }
            ],
        }
        self.session.post(
            "https://temp-mail.club/livewire/message/frontend.actions",
            json=payload,
            headers=lw_headers,
            timeout=10,
        )

        r_box = self.session.get("https://temp-mail.club/mailbox", headers=web_headers, timeout=10)
        email_addr = ""
        app_fingerprint = None
        app_server_memo = None
        box_action_comp = None
        for mb in re.findall(r'wire:initial-data=["\'](.*?)["\']', r_box.text):
            try:
                mb_j = json.loads(html.unescape(mb))
                comp_name = mb_j.get("fingerprint", {}).get("name")
                if comp_name == "frontend.app":
                    email_addr = mb_j.get("serverMemo", {}).get("data", {}).get("email", "")
                    app_fingerprint = mb_j.get("fingerprint")
                    app_server_memo = mb_j.get("serverMemo")
                elif comp_name == "frontend.actions":
                    box_action_comp = mb_j
            except Exception:
                pass

        if not email_addr:
            raise RuntimeError("temp-mail.club web mailbox failed to provision an address")

        return TempEmail(
            address=email_addr,
            provider=self.PROVIDER_NAME,
            token=csrf,
            cookies=self.session.cookies.get_dict(),
            meta={
                "fingerprint": app_fingerprint,
                "serverMemo": app_server_memo,
                "box_action_comp": box_action_comp,
                "csrf": csrf,
                "fake_ip": fake_ip,
                "mode": "web",
            },
        )

    @staticmethod
    def _build_message(m_item: dict, idx: int) -> TempMessage:
        mid = str(m_item.get("id", idx))
        subj = str(m_item.get("subject", ""))
        sender = str(
            m_item.get("sender_email")
            or m_item.get("sender")
            or m_item.get("sender_name")
            or m_item.get("from")
            or ""
        )
        raw_html = str(m_item.get("content", m_item.get("body", "")) or "")
        plain_text = html_to_text(raw_html) if ("<" in raw_html and ">" in raw_html) else raw_html

        link_m = re.search(r'https?://[^\s"\'<>\\]+', raw_html)
        verif_link = link_m.group(0) if link_m else None

        return TempMessage(
            id=mid,
            sender=sender,
            subject=subj,
            preview=plain_text[:160] if plain_text else subj,
            body_text=plain_text,
            body_html=raw_html,
            verification_link=verif_link,
            raw=m_item,
        )

    def get_messages(self, email: TempEmail | str) -> List[TempMessage]:
        mode = email.meta.get("mode", "mapi") if isinstance(email, TempEmail) else "mapi"
        if mode == "web" and isinstance(email, TempEmail):
            web_msgs = self._get_messages_web(email)
            if web_msgs:
                return web_msgs
        return self._get_messages_mapi(email)

    def _get_messages_mapi(self, email: TempEmail | str) -> List[TempMessage]:
        address = email.address if isinstance(email, TempEmail) else str(email).strip()
        if not address:
            return []

        url = f"https://temp-mail.club/api/messages/{address}/{self.INBOX_SECRET}"
        hdrs = {
            "User-Agent": "Temp-Mail-Provide/44 - Android Version: 12",
            "Accept-Encoding": "gzip",
        }
        try:
            r = self.session.get(url, headers=hdrs, timeout=12)
            if r.status_code != 200:
                return []
            raw_msgs = r.json()
            if not isinstance(raw_msgs, list):
                return []
            return [
                self._build_message(m, idx)
                for idx, m in enumerate(raw_msgs)
                if isinstance(m, dict)
            ]
        except Exception:
            return []

    def _get_messages_web(self, email: TempEmail) -> List[TempMessage]:
        meta = email.meta
        app_fingerprint = meta.get("fingerprint")
        app_server_memo = meta.get("serverMemo")
        csrf = meta.get("csrf") or email.token
        if not app_fingerprint or not app_server_memo:
            return []

        fake_ip = meta.get("fake_ip", "")
        lw_msg_headers = {
            "Content-Type": "application/json",
            "X-CSRF-TOKEN": csrf,
            "X-Livewire": "true",
            "Origin": "https://temp-mail.club",
            "Referer": "https://temp-mail.club/mailbox",
            "Accept": "text/html, application/xhtml+xml",
        }
        if fake_ip:
            lw_msg_headers["X-Forwarded-For"] = fake_ip
            lw_msg_headers["X-Real-IP"] = fake_ip
            lw_msg_headers["Client-IP"] = fake_ip

        payload = {
            "fingerprint": app_fingerprint,
            "serverMemo": app_server_memo,
            "updates": [
                {
                    "type": "fireEvent",
                    "payload": {
                        "id": "".join(random.choices(string.ascii_lowercase + string.digits, k=6)),
                        "event": "syncEmail",
                        "params": [email.address],
                    },
                },
                {
                    "type": "fireEvent",
                    "payload": {
                        "id": "".join(random.choices(string.ascii_lowercase + string.digits, k=6)),
                        "event": "fetchMessages",
                        "params": [],
                    },
                },
            ],
        }
        try:
            r_msg = self.session.post(
                "https://temp-mail.club/livewire/message/frontend.app",
                json=payload,
                headers=lw_msg_headers,
                timeout=12,
            )
            if r_msg.status_code == 200:
                res_j = r_msg.json()
                msgs = res_j.get("serverMemo", {}).get("data", {}).get("messages", [])
                return [
                    self._build_message(m_item, idx)
                    for idx, m_item in enumerate(msgs)
                    if isinstance(m_item, dict)
                ]
        except Exception:
            pass
        return []

    def _delete_email_mapi(self, address: str, token: Optional[str] = None) -> bool:
        hdrs = dict(self.mapi_headers)
        if token:
            hdrs["token"] = token
        try:
            r = self.session.delete(
                f"{self.mapi_base}/v2/emails/deleteByToken",
                params={"email": address},
                headers=hdrs,
                timeout=10,
            )
            if r.status_code == 200 and r.json().get("status") == 200:
                return True
        except Exception:
            pass
        return False

    def delete_email(self, email: TempEmail | str) -> bool:
        if isinstance(email, str):
            return self._delete_email_mapi(email.strip())

        meta = email.meta or {}
        if meta.get("mode", "mapi") == "mapi":
            tok = str(email.token or meta.get("token") or "").strip() or None
            return self._delete_email_mapi(email.address, token=tok)

        box_action_comp = meta.get("box_action_comp")
        csrf = meta.get("csrf") or email.token
        if not box_action_comp or not csrf:
            return True

        if email.cookies:
            self.session.cookies.update(email.cookies)

        lw_headers = {
            "Content-Type": "application/json",
            "X-CSRF-TOKEN": csrf,
            "X-Livewire": "true",
            "Origin": "https://temp-mail.club",
            "Referer": "https://temp-mail.club/mailbox",
            "Accept": "text/html, application/xhtml+xml",
        }
        fake_ip = meta.get("fake_ip")
        if fake_ip:
            lw_headers["X-Forwarded-For"] = fake_ip
            lw_headers["X-Real-IP"] = fake_ip
            lw_headers["Client-IP"] = fake_ip

        payload_del = {
            "fingerprint": box_action_comp["fingerprint"],
            "serverMemo": box_action_comp["serverMemo"],
            "updates": [
                {
                    "type": "callMethod",
                    "payload": {
                        "id": "".join(random.choices(string.ascii_lowercase + string.digits, k=6)),
                        "method": "deleteEmail",
                        "params": [],
                    },
                }
            ],
        }
        try:
            r = self.session.post(
                "https://temp-mail.club/livewire/message/frontend.actions",
                json=payload_del,
                headers=lw_headers,
                timeout=10,
            )
            return r.status_code == 200
        except Exception:
            return False
