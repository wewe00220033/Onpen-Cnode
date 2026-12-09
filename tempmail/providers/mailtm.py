# -*- coding: utf-8 -*-
"""
════════════════════════════════════════════════════════════════════════════════
📬 Mail.tm Provider
════════════════════════════════════════════════════════════════════════════════
Standard REST API provider with Bearer Token authentication.
GET  https://api.mail.tm/domains
POST https://api.mail.tm/accounts
POST https://api.mail.tm/token
GET  https://api.mail.tm/messages
GET  https://api.mail.tm/messages/{id}
"""

import requests
from typing import Optional, List
from core.base import BaseTempMailProvider, TempEmail, TempMessage


class MailTmProvider(BaseTempMailProvider):
    PROVIDER_NAME = "mailtm"

    def __init__(self):
        from core.fingerprint import get_dynamic_headers
        self.session = requests.Session()
        self.base_url = "https://api.mail.tm"
        self.headers = get_dynamic_headers({
            "Content-Type": "application/json",
            "Accept": "application/json, text/plain, */*"
        })
        self.session.headers.update(self.headers)

    def get_domains(self) -> List[str]:
        """Fetch live available domains directly from mail.tm API."""
        try:
            r = self.session.get(f"{self.base_url}/domains", timeout=8)
            if r.status_code == 200:
                members = r.json().get("hydra:member", [])
                doms = [m["domain"] for m in members if "domain" in m]
                if doms:
                    return doms
        except Exception:
            pass
        return ["uberip.com"]

    def create_email(self, domain: Optional[str] = None) -> TempEmail:
        # 1. Fetch available domain
        if not domain:
            domains = self.get_domains()
            if not domains:
                raise RuntimeError("mail.tm returned empty domains list")
            domain = domains[0]

        username = self.random_username(12)
        email_addr = f"{username}@{domain}"
        password = self.random_password(14)

        # 2. Register account
        r_acc = self.session.post(
            f"{self.base_url}/accounts",
            json={"address": email_addr, "password": password},
            timeout=12
        )
        if r_acc.status_code not in (200, 201):
            raise RuntimeError(f"mail.tm account creation failed: {r_acc.status_code} {r_acc.text[:80]}")

        # 3. Get JWT Token
        r_tok = self.session.post(
            f"{self.base_url}/token",
            json={"address": email_addr, "password": password},
            timeout=12
        )
        token = ""
        if r_tok.status_code == 200:
            token = r_tok.json().get("token", "")

        return TempEmail(
            address=email_addr,
            provider=self.PROVIDER_NAME,
            password=password,
            token=token,
            meta={"account_id": r_acc.json().get("id", "")}
        )

    def get_messages(self, email: TempEmail | str) -> List[TempMessage]:
        token = email.token if isinstance(email, TempEmail) else ""
        if not token:
            return []

        headers = {"Authorization": f"Bearer {token}"}
        r = self.session.get(f"{self.base_url}/messages", headers=headers, timeout=12)
        if r.status_code != 200:
            return []

        raw_msgs = r.json().get("hydra:member", [])
        messages = []

        for m in raw_msgs:
            mid = m.get("id", "")
            subj = m.get("subject", "")
            sender = m.get("from", {}).get("address", "")
            preview = m.get("intro", "")

            # Fetch full message body
            body_text = ""
            body_html = ""
            if mid:
                try:
                    r_msg = self.session.get(f"{self.base_url}/messages/{mid}", headers=headers, timeout=10)
                    if r_msg.status_code == 200:
                        m_data = r_msg.json()
                        body_text = m_data.get("text", "")
                        html_list = m_data.get("html", [])
                        body_html = html_list[0] if isinstance(html_list, list) and html_list else str(html_list)
                except Exception:
                    pass

            messages.append(TempMessage(
                id=mid,
                sender=sender,
                subject=subj,
                preview=preview,
                body_text=body_text,
                body_html=body_html,
                raw=m
            ))

        return messages

    def delete_email(self, email: TempEmail | str) -> bool:
        """Delete a Mail.tm account and invalidate its JWT session via DELETE /accounts/{id}."""
        if not isinstance(email, TempEmail) or not email.token:
            return False

        headers = {"Authorization": f"Bearer {email.token}"}
        account_id = str((email.meta or {}).get("account_id") or "").strip()
        try:
            if not account_id:
                r_me = self.session.get(f"{self.base_url}/me", headers=headers, timeout=8)
                if r_me.status_code == 200:
                    account_id = str(r_me.json().get("id") or "").strip()
            if not account_id:
                return False
            r_del = self.session.delete(f"{self.base_url}/accounts/{account_id}", headers=headers, timeout=10)
            return r_del.status_code in (200, 204, 404)
        except Exception:
            return False
