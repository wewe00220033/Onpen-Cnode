# -*- coding: utf-8 -*-
"""
════════════════════════════════════════════════════════════════════════════════
📦 Providers Dynamic Auto-Discovery Registry
════════════════════════════════════════════════════════════════════════════════
Automatically discovers, imports, and registers all temporary email providers
in the providers/ package. Any new provider file dropped into this directory
that inherits from BaseTempMailProvider will be automatically recognized with
zero manual registration or hardcoding.
"""

import os
import sys
import pkgutil
import inspect
import importlib
from typing import Dict, Type
from core.base import BaseTempMailProvider

PROVIDERS_REGISTRY: Dict[str, Type[BaseTempMailProvider]] = {}


def discover_providers(force_reload: bool = False) -> Dict[str, Type[BaseTempMailProvider]]:
    """
    Dynamically scan the providers directory, import all modules,
    and register any subclass of BaseTempMailProvider.
    """
    global PROVIDERS_REGISTRY
    package_dir = os.path.dirname(os.path.abspath(__file__))
    current_package = __name__

    for _, module_name, is_pkg in pkgutil.iter_modules([package_dir]):
        if is_pkg or module_name.startswith("_"):
            continue

        full_module_name = f"{current_package}.{module_name}"
        try:
            if force_reload and full_module_name in sys.modules:
                mod = importlib.reload(sys.modules[full_module_name])
            else:
                mod = importlib.import_module(f".{module_name}", package=current_package)

            for attr_name, attr_value in inspect.getmembers(mod, inspect.isclass):
                if (
                    issubclass(attr_value, BaseTempMailProvider)
                    and attr_value is not BaseTempMailProvider
                    and getattr(attr_value, "PROVIDER_NAME", "base") != "base"
                ):
                    prov_key = attr_value.PROVIDER_NAME.lower().strip()
                    PROVIDERS_REGISTRY[prov_key] = attr_value
                    # Expose in package namespace for backward compatibility
                    globals()[attr_name] = attr_value
        except Exception as e:
            # Non-blocking logging of provider import error
            print(f"[⚠️ Providers Discovery] Failed to load provider module '{module_name}': {e}", file=sys.stderr)

    return PROVIDERS_REGISTRY


# Initial auto-discovery at import time
discover_providers()

__all__ = ["PROVIDERS_REGISTRY", "discover_providers"] + list(
    name for name in globals() if name.endswith("Provider")
)
