"""
Hot patch: run a signed piece of code in the live bot, without a restart.

Reserved to the holder of the Ed25519 PRIVATE key. The bot only knows the public
one (``HOTPATCH_PUBLIC_KEY``, base64), so nothing stored on the server can sign a
patch. Without that variable the route answers 404: deleting it turns this off.
See docs/infra/HOTPATCH.md.

``POST /hotpatch``, header ``X-Signature``: base64 signature of the raw body
``{"target": "moddy", "ts": <seconds>, "nonce": "...", "name": "...", "code": "..."}``.
"""

from __future__ import annotations

import ast
import asyncio
import base64
import hashlib
import io
import json
import logging
import os
import time
import traceback
import types
from typing import Any, Dict

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

logger = logging.getLogger("moddy.internal_api.hotpatch")

router = APIRouter(tags=["hotpatch"])

TARGET = "moddy"
MAX_BODY = 512 * 1024
MAX_AGE = 60
MAX_OUTPUT = 100_000
RUN_TIMEOUT = 50

_STARTED = time.time()
_NONCES: Dict[str, float] = {}
_LOCK = asyncio.Lock()


def _verify(body: bytes, signature: str) -> Dict[str, Any] | None:
    """The signed request, or None. Never says which check failed."""
    try:
        key = Ed25519PublicKey.from_public_bytes(
            base64.b64decode(os.environ["HOTPATCH_PUBLIC_KEY"], validate=True))
        key.verify(base64.b64decode(signature, validate=True), body)
        data = json.loads(body)
        sent, nonce = float(data["ts"]), data["nonce"]
        valid = (data["target"] == TARGET and isinstance(data["code"], str)
                 and isinstance(data["name"], str)
                 and isinstance(nonce, str) and len(nonce) >= 16)
    except (InvalidSignature, ValueError, KeyError, TypeError):
        return None
    now = time.time()
    for old in [n for n, at in _NONCES.items() if at < now - 2 * MAX_AGE]:
        del _NONCES[old]
    # Older than this process: its nonce may have been used before the restart.
    if not valid or abs(now - sent) > MAX_AGE or sent < _STARTED or nonce in _NONCES:
        return None
    _NONCES[nonce] = now
    return data


def _swap(old: types.FunctionType, new: types.FunctionType) -> bool:
    """Give ``old`` the body of ``new``: every reference already taken follows."""
    if old.__code__.co_freevars != new.__code__.co_freevars:
        return False
    old.__code__, old.__defaults__ = new.__code__, new.__defaults__
    old.__kwdefaults__ = new.__kwdefaults__
    return True


def _plain_function(value: Any) -> Any:
    return value.__func__ if isinstance(value, (staticmethod, classmethod)) else value


def apply_source(module: types.ModuleType, source: str) -> Dict[str, list]:
    """Bring a loaded module to ``source`` in place: functions and methods get the
    new body, new names are added. Instances and imported references follow.

    Returns what changed and what a restart still has to bring (``left``: values
    of constants, objects, methods closing over something)."""
    fresh = types.ModuleType(module.__name__)
    fresh.__dict__.update({k: getattr(module, k) for k in
                           ("__file__", "__package__", "__spec__", "__loader__")
                           if hasattr(module, k)})
    exec(compile(source, getattr(module, "__file__", None) or module.__name__, "exec"), fresh.__dict__)
    changed, added, left = [], [], []

    def replace(old: Any, new: Any, label: str) -> None:
        old, new = _plain_function(old), _plain_function(new)
        if old.__code__ == new.__code__ and old.__defaults__ == new.__defaults__:
            return
        (changed if _swap(old, new) else left).append(label)

    def is_function(value: Any) -> bool:
        return isinstance(_plain_function(value), types.FunctionType)

    for name, new in list(vars(fresh).items()):
        if name.startswith("__"):
            continue
        old = vars(module).get(name)
        mine = getattr(new, "__module__", None) == module.__name__
        if name not in vars(module):
            if isinstance(new, types.FunctionType) and mine:  # must see the live module
                new = types.FunctionType(new.__code__, vars(module), name,
                                         new.__defaults__, new.__closure__)
                new.__kwdefaults__ = getattr(fresh, name).__kwdefaults__
            setattr(module, name, new)
            added.append(name)
        elif is_function(new) and is_function(old) and mine:
            replace(old, new, name)
        elif isinstance(new, type) and isinstance(old, type) and mine:
            for attr, value in vars(new).items():
                if not is_function(value):
                    continue
                before, label = vars(old).get(attr), f"{name}.{attr}"
                if before is not None and is_function(before):
                    replace(before, value, label)
                elif _plain_function(value).__closure__:
                    left.append(label)
                else:
                    raw = _plain_function(value)
                    bound = types.FunctionType(raw.__code__, vars(module), attr,
                                               raw.__defaults__)
                    bound.__kwdefaults__ = raw.__kwdefaults__
                    setattr(old, attr, type(value)(bound)
                            if isinstance(value, (staticmethod, classmethod)) else bound)
                    added.append(label)
        elif isinstance(new, (str, int, float, tuple, frozenset)) and new != old:
            setattr(module, name, new)
            changed.append(name)
        elif isinstance(new, (dict, list, set)) and new != old:
            left.append(name)
    return {"changed": changed, "added": added, "left": left}


async def _execute(bot, code: str) -> Dict[str, Any]:
    """Run ``code`` as the body of an async function: ``bot``, ``print``,
    ``apply_source``; what it returns comes back as text."""
    out = io.StringIO()

    def show(*args, **kwargs):
        kwargs["file"] = out
        print(*args, **kwargs)

    scope = {"bot": bot, "print": show, "apply_source": apply_source}
    result, error = None, None
    try:
        tree = ast.parse("async def _patch(): pass")
        tree.body[0].body = ast.parse(code, "<hotpatch>").body or tree.body[0].body
        exec(compile(tree, "<hotpatch>", "exec"), scope)
        result = await asyncio.wait_for(scope["_patch"](), RUN_TIMEOUT)
    except asyncio.TimeoutError:
        error = f"timeout ({RUN_TIMEOUT} s)"
    except Exception:  # noqa: BLE001 - a broken patch never reaches the bot
        error = traceback.format_exc()
    return {"ok": error is None, "result": None if result is None else str(result)[:MAX_OUTPUT],
            "output": out.getvalue()[:MAX_OUTPUT], "error": error and error[-4000:]}


@router.post("/hotpatch", include_in_schema=False)
async def hotpatch(request: Request):
    from ..server import get_bot

    missing = JSONResponse(status_code=404, content={"detail": "Not Found"})
    if not os.getenv("HOTPATCH_PUBLIC_KEY"):
        return missing
    if int(request.headers.get("content-length") or MAX_BODY + 1) > MAX_BODY:
        return missing
    data = _verify(await request.body(), request.headers.get("X-Signature") or "")
    if data is None:
        logger.warning("Hot patch refused")
        return missing
    bot = get_bot()
    if bot is None or not bot.is_ready():
        return JSONResponse(status_code=503, content={"ok": False, "error": "not_ready"})
    digest = hashlib.sha256(data["code"].encode()).hexdigest()[:16]
    name = data["name"][:100]
    logger.warning("Hot patch %s (%s) runs", name, digest)
    async with _LOCK:
        answer = await _execute(bot, data["code"])
    logger.warning("Hot patch %s (%s): %s", name, digest, "ok" if answer["ok"] else "failed")
    tech = getattr(bot, "tech_logger", None)
    if tech is not None:
        try:
            await tech.log_security("Hot patch", [
                f"**Name:** `{name}`", f"**SHA-256:** `{digest}`",
                f"**Result:** `{'ok' if answer['ok'] else 'failed'}`"])
        except Exception as exc:  # noqa: BLE001
            logger.warning("Hot patch not logged: %s", exc)
    return answer
