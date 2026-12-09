#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Infinall AI (app.infinall.ai) — 100% Pure HTTP Pool Health & Cache Refresh
Protected by Burn Guard (only 401/403 from /auth/refresh revokes) and Locked Mutation
so concurrent bridge token rotations are NEVER overwritten with stale snapshots.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

if sys.platform == "win32":
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from infinall_chat import InfinallClient  # noqa: E402
from infinall_create import build_account_record, register_one_account  # noqa: E402
from infinall_runtime import (  # noqa: E402
    AuthExpiredError,
    InfinallError,
    RateLimitError,
    WafOrCaptchaBlockError,
    atomic_write_json,
    mask_token,
    now_cairo_str,
)


def refresh_pool(
    client: InfinallClient,
    sync_models: bool = True,
    prune_dead: bool = False,
    check_all: bool = False,
) -> Dict[str, Any]:
    """Validate accounts live with Burn Guard & per-account atomic locked metadata merge."""
    client.clear_expired_cooldowns()
    snapshot = client.load_accounts()
    if not snapshot:
        raise AuthExpiredError("accounts_infinall.json is empty. Run `python infinall_create.py` first.")

    cfg = client.cfg_mgr.get()
    tz = str(cfg.defaults["timezone"])
    models_cache_path = cfg.resolve_path("models_cache_file")

    report: List[Dict[str, Any]] = []
    first_healthy_token: Optional[str] = None
    dead_revoked_emails: set[str] = set()

    for acc in snapshot:
        email = str(acc.get("email") or "?")
        em_low = email.strip().lower()
        is_revoked_status = str(acc.get("status") or "").startswith("auth_revoked")
        if not check_all and acc.get("active") is False and is_revoked_status:
            if prune_dead:
                dead_revoked_emails.add(em_low)
            report.append({"email": email, "ok": False, "status": acc.get("status"), "skipped": True})
            continue

        try:
            # 1. Atomically rotates refresh_token under FileLock; only 401/403 from /auth/refresh revokes.
            fresh = client.refresh_account_token(email)
        except AuthExpiredError as exc:
            if exc.status_code in (401, 403) and prune_dead:
                dead_revoked_emails.add(em_low)
            report.append({"email": email, "ok": False, "status": f"auth_revoked_{exc.status_code or 401}", "error": str(exc)})
            continue
        except (RateLimitError, WafOrCaptchaBlockError, InfinallError) as exc:
            # Burn Guard: transient network/429/WAF error NEVER marks account revoked or deletes it
            report.append({"email": email, "ok": False, "status": "transient_error", "error": str(exc)})
            continue

        if not first_healthy_token:
            first_healthy_token = str(fresh.get("access_token") or "")

        try:
            meta_rec = build_account_record(
                client=client,
                email=email,
                device_id=str(fresh["device_id"]),
                access_token=str(fresh["access_token"]),
                refresh_token=str(fresh["refresh_token"]),
                source=str(acc.get("source") or "refresh"),
                referred_by=str(acc.get("referred_by") or "") or None,
            )
            # Atomic locked metadata merge: NEVER clobbers newer refresh_token rotated concurrently!
            meta_fields = (
                "id", "username", "plan", "free_credits", "pro_credits", "total_credits",
                "referral_code", "rewarded_count", "credits_earned",
            )

            def _merge_meta(latest_list: List[Dict[str, Any]]) -> None:
                for cur in latest_list:
                    if str(cur.get("email") or "").strip().lower() == em_low:
                        for fk in meta_fields:
                            cur[fk] = meta_rec[fk]
                        cur["updated_at"] = now_cairo_str(tz)
                        break

            client.store.mutate(_merge_meta)
            report.append({
                "email": meta_rec["email"],
                "ok": True,
                "status": "active",
                "credits": meta_rec["total_credits"],
                "referral_code": meta_rec["referral_code"],
                "rewarded_count": meta_rec["rewarded_count"],
                "expires_at_cairo": fresh.get("expires_at_cairo"),
                "token_preview": mask_token(str(fresh.get("access_token") or "")),
            })
        except Exception as exc:
            # Token refresh succeeded; metadata/profile call failed transiently -> keep account ACTIVE!
            report.append({
                "email": email,
                "ok": True,
                "status": "active_meta_warn",
                "credits": fresh.get("total_credits", 0),
                "warning": str(exc),
                "expires_at_cairo": fresh.get("expires_at_cairo"),
                "token_preview": mask_token(str(fresh.get("access_token") or "")),
            })

    if prune_dead and dead_revoked_emails:
        client.store.mutate(
            lambda lst: lst.__setitem__(
                slice(None),
                [a for a in lst if str(a.get("email") or "").strip().lower() not in dead_revoked_emails],
            )
        )

    final_accounts = client.load_accounts()
    active_final = [a for a in final_accounts if a.get("active") is not False]
    total_credits = sum(int(a.get("total_credits") or 0) for a in active_final)

    models_synced = False
    chat_count = 0
    image_count = 0
    if sync_models and first_healthy_token:
        chat_cat = client.get_chat_models(first_healthy_token)
        create_cat = client.get_create_models(first_healthy_token)
        atomic_write_json(
            models_cache_path,
            {"synced_at": now_cairo_str(tz), "chat": chat_cat, "create": create_cat},
        )
        chat_count = len(chat_cat.get("models") or [])
        image_count = len(create_cat.get("image") or [])
        models_synced = True

    return {
        "accounts_total": len(final_accounts),
        "accounts_active": len(active_final),
        "total_credits": total_credits,
        "models_synced": models_synced,
        "chat_models": chat_count,
        "image_models": image_count,
        "accounts": report,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Infinall AI Pool Health & Model Cache Refresh")
    parser.add_argument("--all", action="store_true", help="Re-check previously revoked accounts too")
    parser.add_argument("--prune-dead", action="store_true", help="Remove confirmed 401/403 revoked accounts")
    parser.add_argument("--no-models", action="store_true", help="Skip syncing models_cache_infinall.json")
    parser.add_argument("--auto-create", type=int, default=0, help="Provision N new accounts before refreshing")
    parser.add_argument("--ref", default=None, help="Referral code for --auto-create (or 'auto')")
    parser.add_argument("--json", action="store_true", help="Print JSON summary")
    args = parser.parse_args()

    client = InfinallClient()
    for _ in range(max(0, args.auto_create)):
        register_one_account(client=client, referral_code=args.ref)

    summary = refresh_pool(
        client=client,
        sync_models=not args.no_models,
        prune_dead=args.prune_dead,
        check_all=args.all,
    )

    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0

    print(
        f"== Infinall Pool Refresh ({summary['accounts_active']}/{summary['accounts_total']} active "
        f"| total_credits={summary['total_credits']}) =="
    )
    for row in summary["accounts"]:
        if row.get("ok"):
            print(
                f"  [✅] {row['email']} | status={row['status']} | credits={row.get('credits')} "
                f"| ref={row.get('referral_code', '-')} | exp={row.get('expires_at_cairo')}"
            )
        else:
            print(f"  [❌] {row['email']} | status={row.get('status')} | {row.get('error', 'skipped')}")
    if summary["models_synced"]:
        print(
            f"[+] Synced models cache: {summary['chat_models']} chat models, {summary['image_models']} image models."
        )
    return 0 if summary["accounts_active"] > 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
