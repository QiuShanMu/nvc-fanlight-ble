"""Load pure integration modules for tests without HA and without shadowing stdlib select."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
from types import ModuleType

COMPONENT_DIR = Path(__file__).resolve().parents[1] / "custom_components" / "nvc_fanlight"


def load_module(name: str, filename: str) -> ModuleType:
    if name in sys.modules:
        return sys.modules[name]
    path = COMPONENT_DIR / filename
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def load_protocol() -> ModuleType:
    return load_module("protocol", "protocol.py")


def load_runtime() -> ModuleType:
    load_protocol()
    return load_module("runtime", "runtime.py")


def load_mgmt_adv() -> ModuleType:
    return load_module("mgmt_adv", "mgmt_adv.py")
