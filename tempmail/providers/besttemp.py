# -*- coding: utf-8 -*-
"""
════════════════════════════════════════════════════════════════════════════════
📬 BestTemporaryEmail Provider (besttemporaryemail.com)
════════════════════════════════════════════════════════════════════════════════
Livewire v3 automated client.
Retrieves OTPs and SendGrid verification links automatically.
"""

import re
import json
import html
from typing import Optional, List
import requests
from core.base import BaseTempMailProvider, TempEmail, TempMessage


class BestTempEmailProvider(BaseTempMailProvider):
    PROVIDER_NAME = "besttemp"

    def get_domains(self) -> List[str]:
        return ["aboodbab.com", "besttemporaryemail.com"]

    def __init__(self):
        from core.fingerprint import get_dynamic_headers
        self.session = requests.Session()
        self.headers = get_dynamic_headers({
            "Referer": "https://besttemporaryemail.com/",
        })

    def create_email(self, domain: Optional[str] = None) -> TempEmail:
        r = self.session.get("https://besttemporaryemail.com/", headers=self.headers, timeout=15)
        if r.status_code != 200:
            raise RuntimeError(f"besttemporaryemail get failed: {r.status_code}")

        csrf_m = re.search(r'<meta name="csrf-token" content="([^"]+)"', r.text)
        csrf = csrf_m.group(1) if csrf_m else ""

        snaps_raw = re.findall(r'wire:snapshot="([^"]*(?:&quot;[^"]*)*)"', r.text)
        app_snap = None
        for raw in snaps_raw:
            decoded = html.unescape(raw)
            try:
                data = json.loads(decoded)
                if data.get("memo", {}).get("name") == "frontend.app":
                    app_snap = decoded
                    break
            except Exception:
                pass

        if not app_snap:
            raise RuntimeError("besttemporaryemail: frontend.app snapshot not found")

        data = json.loads(app_snap)
        email_addr = data.get("data", {}).get("email", "")

        # If initial snapshot is empty, try extracting from raw HTML or raise to trigger failover
        if not email_addr:
            m_email = re.search(r'[\w\.-]+@[\w\.-]+\.\w+', r.text)
            if m_email and not any(k in m_email.group(0).lower() for k in ["example", "schema.org", "w3.org"]):
                email_addr = m_email.group(0)

        if not email_addr:
            raise RuntimeError("besttemporaryemail: mailbox returned empty email address")

        return TempEmail(
            address=email_addr,
            provider=self.PROVIDER_NAME,
            token=csrf,
            meta={"snapshot": app_snap, "csrf": csrf}
        )

    def get_messages(self, email: TempEmail | str) -> List[TempMessage]:
        address = email.address if isinstance(email, TempEmail) else email
        csrf = email.token if isinstance(email, TempEmail) else ""
        snapshot = email.meta.get("snapshot", "") if isinstance(email, TempEmail) else ""

        if not csrf or not snapshot:
            # Re-fetch page to obtain fresh snapshot and csrf
            r = self.session.get("https://besttemporaryemail.com/", headers=self.headers, timeout=12)
            if r.status_code == 200:
                c_m = re.search(r'<meta name="csrf-token" content="([^"]+)"', r.text)
                csrf = c_m.group(1) if c_m else csrf
                snaps = re.findall(r'wire:snapshot="([^"]*(?:&quot;[^"]*)*)"', r.text)
                for s in snaps:
                    dec = html.unescape(s)
                    try:
                        if json.loads(dec).get("memo", {}).get("name") == "frontend.app":
                            snapshot = dec
                            break
                    except Exception:
                        pass

        if not snapshot or not csrf:
            return []

        post_headers = {
            **self.headers,
            "content-type": "application/json",
            "x-livewire": "",
            "x-csrf-token": csrf,
        }
        payload = {
            "_token": csrf,
            "components": [{
                "snapshot": snapshot,
                "updates": {"email": address},
                "calls": [{"path": "", "method": "__dispatch", "params": ["fetchMessages", {}]}],
            }],
        }

        r2 = self.session.post("https://besttemporaryemail.com/livewire/update", headers=post_headers, json=payload, timeout=15)
        if r2.status_code != 200:
            return []

        comps = r2.json().get("components", [])
        if not comps:
            return []

        new_snap = comps[0].get("snapshot", "")
        if not new_snap:
            return []

        snap_data = json.loads(new_snap)
        msgs_raw = snap_data.get("data", {}).get("messages", [])
        msgs = msgs_raw[0] if isinstance(msgs_raw, list) and msgs_raw and isinstance(msgs_raw[0], list) else msgs_raw

        messages = []
        if isinstance(msgs, list):
            for i, m in enumerate(msgs):
                if isinstance(m, dict):
                    subj = m.get("subject", "")
                    sender = m.get("sender_email", "")
                    body = m.get("content", "") or m.get("body", "")
                    
                    # Extract SendGrid or other verification link
                    links = re.findall(r'https?://[^\s"\'<>\\]+', body)
                    verif_link = links[0] if links else None

                    messages.append(TempMessage(
                        id=str(m.get("id") or i),
                        sender=sender,
                        subject=subj,
                        preview=subj,
                        body_text=body,
                        body_html=body,
                        verification_link=verif_link,
                        raw=m
                    ))

        return messages
