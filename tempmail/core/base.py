# -*- coding: utf-8 -*-
"""
════════════════════════════════════════════════════════════════════════════════
🏛️ Base TempMail Provider Interface — Core Abstraction
════════════════════════════════════════════════════════════════════════════════
Standardized contract for all temporary email services.
Enables 1-line creation, message polling, and OTP extraction across any provider.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any, Callable
import html
import re
import time
import secrets
import string


def html_to_text(content: str) -> str:
    """Convert HTML email content into clean visible plain text."""
    if not content:
        return ""
    cleaned = re.sub(r"<!--.*?-->", " ", content, flags=re.S)
    cleaned = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", cleaned, flags=re.S | re.I)
    cleaned = re.sub(r"<[/!]?[a-zA-Z][^>]*>", " ", cleaned)
    cleaned = html.unescape(cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


@dataclass
class TempMessage:
    """Standardized email message data model."""
    id: str
    sender: str
    subject: str
    body_text: str = ""
    body_html: str = ""
    preview: str = ""
    timestamp: Optional[float] = None
    verification_link: Optional[str] = None
    raw: Dict[str, Any] = field(default_factory=dict)


@dataclass
class TempEmail:
    """Standardized email account representation."""
    address: str
    provider: str
    password: str = ""
    token: str = ""
    code: str = ""
    cookies: Dict[str, str] = field(default_factory=dict)
    meta: Dict[str, Any] = field(default_factory=dict)
    raw: Dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)


class BaseTempMailProvider(ABC):
    """
    Abstract Base Class for Temporary Email Providers.
    Every provider must implement `create_email` and `get_messages`.
    """
    PROVIDER_NAME: str = "base"
    SUPPORTS_GMAIL_ALIASES: bool = False
    SUPPORTS_OUTLOOK_ALIASES: bool = False

    def get_domains(self) -> List[str]:
        """
        Return list of domains supported/provided by this provider.
        Subclasses should override to provide static or live fetched domain lists.
        """
        domains = []
        if self.SUPPORTS_GMAIL_ALIASES:
            domains.extend(["gmail.com", "googlemail.com"])
        if self.SUPPORTS_OUTLOOK_ALIASES:
            domains.extend(["outlook.com", "hotmail.com"])
        return list(dict.fromkeys(domains))

    def supports_domain(self, domain: Optional[str]) -> bool:
        """
        Check if this provider can provision an email with the requested domain.
        If domain is None or empty, returns True (any domain is acceptable).
        """
        if not domain:
            return True
        dom = domain.lower().strip().lstrip("@")

        if dom in ("gmail", "googlemail", "gmail.com", "googlemail.com"):
            return self.SUPPORTS_GMAIL_ALIASES
        if dom in ("outlook", "hotmail", "outlook.com", "hotmail.com"):
            return self.SUPPORTS_OUTLOOK_ALIASES

        supported = [d.lower().strip().lstrip("@") for d in self.get_domains()]
        return dom in supported

    @abstractmethod
    def create_email(self, domain: Optional[str] = None) -> TempEmail:
        """Create or provision a new temporary email address."""
        pass

    @abstractmethod
    def get_messages(self, email: TempEmail | str) -> List[TempMessage]:
        """Fetch all messages currently in the inbox."""
        pass

    def delete_email(self, email: TempEmail | str) -> bool:
        """Delete/dispose the email address (if supported by provider)."""
        return True

    def wait_otp(
        self,
        email: TempEmail | str,
        timeout: int = 60,
        pattern: str = r'\b(\d{4,8})\b',
        poll_interval: float = 3.0,
        seen_ids: Optional[set] = None
    ) -> Optional[str]:
        """
        Poll inbox until an OTP code matching `pattern` arrives or `timeout` expires.
        Strips HTML/CSS tags before matching default OTP patterns to avoid matching
        CSS hex colors (#333333) or tracking image IDs.
        Returns the OTP string (e.g. '123456') or None.
        """
        start = time.time()
        default_pattern = r'\b(\d{4,8})\b'
        is_default_pattern = (pattern == default_pattern)
        regex = re.compile(pattern)
        preferred_regex = re.compile(r'\b(\d{6})\b')
        contextual_regex = re.compile(
            r'(?:your\s+login\s+code|login\s+code|verification\s+code|security\s+code|otp|passcode|pin)'
            r'\D{0,40}\b(\d{6})\b',
            re.IGNORECASE,
        )
        seen = seen_ids if seen_ids is not None else set()

        while time.time() - start < timeout:
            try:
                messages = self.get_messages(email)
                for msg in messages:
                    if msg.id and msg.id in seen:
                        continue

                    cleaned_fields = [
                        html_to_text(raw) if ("<" in raw and ">" in raw) else raw
                        for raw in (msg.subject, msg.preview, msg.body_text, msg.body_html)
                        if raw
                    ]

                    if not is_default_pattern:
                        raw_fields = [r for r in (msg.subject, msg.preview, msg.body_text, msg.body_html) if r]
                        for candidate in cleaned_fields + raw_fields:
                            m = regex.search(candidate)
                            if m:
                                return m.group(1) if m.groups() else m.group(0)
                    else:
                        for pat in (contextual_regex, preferred_regex, regex):
                            for candidate in cleaned_fields:
                                m = pat.search(candidate)
                                if m:
                                    return m.group(1) if m.groups() else m.group(0)

                    if msg.id:
                        seen.add(msg.id)
            except Exception:
                pass

            time.sleep(poll_interval)
        return None

    def wait_verification_link(
        self,
        email: TempEmail | str,
        timeout: int = 60,
        filter_domain: Optional[str] = None,
        poll_interval: float = 3.0
    ) -> Optional[str]:
        """
        Poll inbox until a verification/activation link arrives or timeout expires.
        """
        start = time.time()
        link_regex = re.compile(r'https?://[^\s"\'<>\\]+')

        while time.time() - start < timeout:
            try:
                messages = self.get_messages(email)
                for msg in messages:
                    if msg.verification_link:
                        if not filter_domain or filter_domain in msg.verification_link:
                            return msg.verification_link

                    content = f"{msg.body_html} {msg.body_text}"
                    links = link_regex.findall(content)
                    for l in links:
                        if filter_domain and filter_domain not in l:
                            continue
                        if any(kw in l.lower() for kw in ["verify", "confirm", "activate", "token", "click"]):
                            return l
            except Exception:
                pass

            time.sleep(poll_interval)
        return None

    def wait_between(
        self,
        email: TempEmail | str,
        before: str,
        after: str = "",
        timeout: int = 60,
        poll_interval: float = 3.0,
        seen_ids: Optional[set] = None
    ) -> Optional[str]:
        """
        Poll inbox and extract whatever text exists between `before` and `after`.
        Works seamlessly for verification links, codes, tokens, or any custom text.
        """
        start = time.time()
        seen = seen_ids if seen_ids is not None else set()

        while time.time() - start < timeout:
            try:
                messages = self.get_messages(email)
                for msg in messages:
                    if msg.id and msg.id in seen:
                        continue

                    for content in [msg.body_html, msg.body_text, msg.subject]:
                        if not content or before not in content:
                            continue

                        idx_start = content.find(before) + len(before)
                        if after:
                            idx_end = content.find(after, idx_start)
                            if idx_end != -1:
                                return content[idx_start:idx_end].strip()
                        else:
                            return content[idx_start:].strip()

                    if msg.id:
                        seen.add(msg.id)
            except Exception:
                pass

            time.sleep(poll_interval)
        return None

    def wait_message(
        self,
        email: TempEmail | str,
        timeout: int = 60,
        sender_filter: Optional[str] = None,
        subject_filter: Optional[str] = None,
        handler: Optional[Callable[[TempMessage], Any]] = None,
        poll_interval: float = 3.0,
        seen_ids: Optional[set] = None
    ) -> Optional[Any]:
        """
        Poll inbox until a new message arrives.
        - If handler is provided: calls handler(msg) and returns its result if truthy.
        - If handler is None: returns the full TempMessage object directly.
        Allows external scripts 100% control to parse OTPs, links, or custom formats.
        """
        start = time.time()
        seen = seen_ids if seen_ids is not None else set()

        while time.time() - start < timeout:
            try:
                messages = self.get_messages(email)
                for msg in messages:
                    if msg.id and msg.id in seen:
                        continue

                    # Filter by sender if requested
                    if sender_filter and sender_filter.lower() not in (msg.sender or "").lower():
                        continue

                    # Filter by subject if requested
                    if subject_filter and subject_filter.lower() not in (msg.subject or "").lower():
                        continue

                    # If custom handler passed, execute it
                    if handler:
                        result = handler(msg)
                        if result is not None:
                            return result
                    else:
                        # Return full raw TempMessage object for external handling
                        return msg

                    if msg.id:
                        seen.add(msg.id)
            except Exception:
                pass

            time.sleep(poll_interval)
        return None

    @staticmethod
    def random_password(length: int = 14) -> str:
        """Generate a cryptographically safe password."""
        chars = string.ascii_letters + string.digits + "!@#$*"
        return "".join(secrets.choice(chars) for _ in range(length))

    @staticmethod
    def random_username(length: int = 10) -> str:
        """Generate a random lowercase alphanumeric username."""
        chars = string.ascii_lowercase + string.digits
        return "".join(secrets.choice(chars) for _ in range(length))
