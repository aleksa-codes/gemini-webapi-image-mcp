"""
MCP Server for Gemini image generation/editing via browser cookies.

Unofficial web client (NOT the official Gemini API): authenticates with
__Secure-1PSID / __Secure-1PSIDTS cookies, same as a logged-in browser.
No API keys. Free, but cookies expire and must be refreshed periodically.

Image-only: generate, edit, delete chats, reset, status. No chat reads.

Built on HanaokaYuzu/gemini-webapi (2.x). The request layer is patched
with browser-captured parameters that route to the fast image path;
response parsing, model discovery, and full-size downloads are native
to the library.
"""

import asyncio
import json
import logging
import os
import sys
import tempfile
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from mcp.server.mcpserver import MCPServer, Context
from mcp.types import ToolAnnotations

if TYPE_CHECKING:
    from curl_cffi.requests import Cookies

# ---------------------------------------------------------------------------
# Logging (stderr only — stdout reserved for MCP stdio transport)
# ---------------------------------------------------------------------------
logger = logging.getLogger("gemini_image_mcp")
logger.addHandler(logging.StreamHandler(sys.stderr))
logger.setLevel(logging.INFO)
logger.propagate = False  # own stderr handler only — root propagation double-prints

# gemini_webapi logs cookie/init progress through loguru at DEBUG; keep it
# quiet unless someone debugs the library itself.
try:
    from loguru import logger as _loguru

    _loguru.disable("gemini_webapi")
except ImportError:
    pass

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
_env_output_dir = os.environ.get("GEMINI_OUTPUT_DIR")
IMAGES_DIR = Path(_env_output_dir).expanduser().resolve() if _env_output_dir else Path.home() / "Pictures" / "gemini"

# Hard ceiling for a single generation call (seconds). Override with GEMINI_GEN_TIMEOUT.
GEN_TIMEOUT = float(os.environ.get("GEMINI_GEN_TIMEOUT", "600"))
# Per-image cap for the download+save step (seconds). Override with GEMINI_DOWNLOAD_TIMEOUT.
DOWNLOAD_TIMEOUT = float(os.environ.get("GEMINI_DOWNLOAD_TIMEOUT", "60"))

# Optional stage timing: set GEMINI_DEBUG_TIMING=1 to log per-stage wall-time.
_DEBUG_TIMING = os.environ.get("GEMINI_DEBUG_TIMING") == "1"
# Native full-size fetch (RPC) costs extra time per image; disable with
# GEMINI_SKIP_2X=1 to take the smaller preview instead.
_SKIP_2X = os.environ.get("GEMINI_SKIP_2X", "0") != "0"
# Skip the model-id remap in patched_request (which forces the fast image
# model). Set to "1" to send the discovered model as-is. Debugging only.
_NO_REMAP = os.environ.get("GEMINI_NO_REMAP") == "1"
# Skip the browser body-param injection, keeping header override + temp flag.
# Diagnostic only: bisects Google-side 4xx/auth failures. Debugging only.
_NO_BODY = os.environ.get("GEMINI_NO_BODY") == "1"

# Natural-language aspect hints appended to the prompt (Nano Banana follows
# phrasing better than parameters). 1:1 is the model default, no hint needed.
_ASPECT_HINTS = {
    "1:1": "",
    "16:9": "wide landscape 16:9 aspect ratio",
    "9:16": "tall portrait 9:16 aspect ratio",
    "4:3": "4:3 aspect ratio",
    "3:2": "3:2 aspect ratio",
}


def _stage(label: str, t0: float) -> float:
    """Log elapsed seconds since t0 for a named stage when timing is enabled."""
    import time
    now = time.monotonic()
    if _DEBUG_TIMING:
        logger.info("[timing] %s: %.2fs", label, now - t0)
    return now

# ---------------------------------------------------------------------------
# Cookie resolution: env vars → browser-cookie3 → error
# ---------------------------------------------------------------------------

_GEMINI_COOKIE_DOMAINS = (".google.com", "gemini.google.com", ".gemini.google.com")


def _resolve_cookies() -> tuple[str, str, Optional["Cookies"]]:
    """Resolve Gemini auth cookies with clear priority chain.

    1. Environment variables GEMINI_PSID / GEMINI_PSIDTS (explicit override).
    2. Chrome browser cookies via browser-cookie3 (automatic, full jar).
    3. RuntimeError with actionable instructions.

    Returns (psid, psidts, jar). jar is None for the env override.
    Cookie values are never logged.
    """
    # --- Priority 1: explicit env vars ---
    psid = os.environ.get("GEMINI_PSID", "")
    psidts = os.environ.get("GEMINI_PSIDTS", "")
    if psid:
        logger.info("Using Gemini cookies from environment variables")
        return psid, psidts, None

    # --- Priority 2: Chrome browser cookies ---
    try:
        import browser_cookie3
        from curl_cffi.requests import Cookies

        cookie_file = os.environ.get("CHROME_COOKIE_FILE") or None
        cj = browser_cookie3.chrome(cookie_file=cookie_file)
        jar = Cookies()
        for cookie in cj:
            # browser-cookie3 uses a substring filter, so country domains such as
            # .google.com.bd also match but cannot authenticate Gemini.
            # Send every cookie a request to Gemini would carry: Google rejects a
            # jar pruned to PSID/PSIDTS with HTTP 400 on the first RPC.
            if cookie.domain not in _GEMINI_COOKIE_DOMAINS or not cookie.value:
                continue
            jar.set(
                cookie.name,
                cookie.value,
                domain=cookie.domain,
                path=cookie.path,
                secure=cookie.secure,
            )
            if cookie.domain == ".google.com" and cookie.name == "__Secure-1PSID":
                psid = cookie.value
            elif cookie.domain == ".google.com" and cookie.name == "__Secure-1PSIDTS":
                psidts = cookie.value
        if psid:
            logger.info("Using Gemini cookies from Chrome browser")
            return psid, psidts, jar
        logger.warning("browser-cookie3: no __Secure-1PSID cookie found in Chrome")
    except ImportError:
        logger.warning("browser-cookie3 not installed — cannot read cookies from Chrome")
    except Exception as exc:
        logger.warning("browser-cookie3: failed to read Chrome cookies — %s", type(exc).__name__)

    # --- Nothing worked ---
    raise RuntimeError(
        "Gemini cookies not found. Options:\n"
        "  1. Log into gemini.google.com in Chrome and install browser-cookie3, or\n"
        "  2. Set GEMINI_PSID (and optionally GEMINI_PSIDTS) environment variables."
    )


def _clear_cookie_cache() -> None:
    """Remove cached session cookies so the next init uses fresh browser values."""
    cache_dir = Path(
        os.environ.get("GEMINI_COOKIE_PATH")
        or Path(tempfile.gettempdir()) / "gemini_webapi"
    ).expanduser()
    for path in cache_dir.glob(".cached_cookies_*.json"):
        try:
            path.unlink()
        except OSError:
            pass


def _new_client(
    psid: str,
    psidts: str,
    jar: Optional["Cookies"],
    account_index: int,
):
    from gemini_webapi import GeminiClient

    client = GeminiClient(
        secure_1psid=psid,
        secure_1psidts=psidts or None,
        account_index=account_index,
    )
    if jar is not None:
        client.cookies = jar
    return client


async def _init_client(
    psid: str,
    psidts: str,
    jar: Optional["Cookies"],
    account_index: int,
    *,
    timeout: float = 300,
    watchdog_timeout: float = 45,
    auto_refresh: bool = True,
):
    """Initialise the client, retrying once without a stale cookie cache."""
    from gemini_webapi import APIError, AuthError
    from gemini_webapi.constants import AccountStatus

    for attempt in (1, 2):
        client = _new_client(psid, psidts, jar, account_index)
        try:
            await client.init(
                timeout=timeout,
                watchdog_timeout=watchdog_timeout,
                auto_close=False,
                auto_refresh=auto_refresh,
            )
            if client.account_status == AccountStatus.UNAUTHENTICATED:
                raise AuthError("Gemini session is not authenticated")
            return client
        except (APIError, AuthError) as exc:
            try:
                await client.close()
            except Exception:
                pass
            if attempt == 1 and jar is not None:
                logger.warning(
                    "Gemini auth failed (%s); clearing the cookie cache and retrying",
                    type(exc).__name__,
                )
                _clear_cookie_cache()
                continue
            raise

    raise RuntimeError("Gemini client initialisation failed")


# ---------------------------------------------------------------------------
# Lifespan: connect in the background so MCP startup never waits on Google
# ---------------------------------------------------------------------------

@asynccontextmanager
async def app_lifespan(server):
    state = {
        "gemini_client": None,
        "client_error": None,
        "ready": asyncio.Event(),
        "init_task": None,
    }

    async def connect():
        try:
            psid, psidts, jar = _resolve_cookies()
            account_index = int(os.environ.get("GEMINI_ACCOUNT_INDEX", "0"))
            if account_index:
                logger.info("Using Google account index: %d", account_index)
            client = await _init_client(psid, psidts, jar, account_index)
            _patch_client(client)
            state["gemini_client"] = client
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            state["client_error"] = exc
            logger.error(
                "Gemini client initialisation failed: %s: %s",
                type(exc).__name__,
                exc,
            )
        finally:
            state["ready"].set()

    state["init_task"] = asyncio.create_task(connect())
    yield state

    task = state["init_task"]
    if task and not task.done():
        task.cancel()
    if task:
        try:
            await task
        except asyncio.CancelledError:
            pass
    client = state["gemini_client"]
    if client is not None:
        await client.close()


mcp = MCPServer("gemini-webapi-image-mcp", lifespan=app_lifespan)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

async def _get_client(ctx: Context):
    state = ctx.request_context.lifespan_context
    await state["ready"].wait()
    if state["client_error"] is not None:
        raise RuntimeError(
            f"Gemini client failed to start: {state['client_error']}"
        ) from state["client_error"]
    client = state["gemini_client"]
    if client is None:
        raise RuntimeError("Gemini client is not available")
    return client


def _normalize_cid(cid: str) -> Optional[str]:
    """Return a clean Gemini chat id, or None when it cannot be valid."""
    cleaned = cid.strip()
    if not cleaned.startswith("c_") or len(cleaned) <= 2:
        return None
    if not all(ch.isalnum() or ch in "_-" for ch in cleaned):
        return None
    return cleaned


_image_mode = False
_temporary_mode = False
_image_lock = asyncio.Lock()


def _patch_client(gemini_client):
    """Patch GeminiClient request layer for fast image generation.

    1. Override model ID in header (Google rotates IDs periodically).
    2. Add browser-compatible body params during image generation.
    3. Inject the temporary (no-history) flag when requested.

    Response parsing, model discovery, and full-size downloads are native
    to gemini-webapi 2.x and intentionally left alone.
    """
    # Model id used by the browser for fast image generation (Flash).
    # Override via GEMINI_IMAGE_MODEL_ID if Google rotates it.
    _IMAGE_MODEL_ID = os.environ.get("GEMINI_IMAGE_MODEL_ID", "56fdd199312815e2")
    # Capability flags array — the browser sends [4,5,6,8].
    _IMAGE_MODEL_CAPS = "[4,5,6,8]"

    # Browser-compatible body params (indices in inner_req_list), captured from a
    # real browser image-generation request. These route the request to the fast
    # image path.
    _BROWSER_PARAMS = {
        1: [os.environ.get("GEMINI_LANGUAGE", "en")],
        6: [1],
        7: 1,
        10: 1,
        11: 0,
        17: [[1]],
        18: 0,
        27: 1,
        30: [4],
        41: [1],
        53: 0,
        61: [],
        68: 2,
    }

    http = gemini_client.client  # curl_cffi.AsyncSession
    _orig_request = http.request

    async def patched_request(method, url, **kwargs):
        global _image_mode, _temporary_mode

        # Only touch StreamGenerate traffic issued while an image tool runs.
        if not (method == "POST" and "StreamGenerate" in str(url) and _image_mode):
            return await _orig_request(method, url, **kwargs)

        headers = kwargs.get("headers") or {}

        # Per-request UUID — the browser uses an UPPERCASE uuid, embedded in
        # both jspb headers AND inner[59], all three must match.
        req_uuid = str(uuid.uuid4()).upper()

        # Replace the model header with the exact browser shape for fast image
        # generation. Browser: [1,null,null,null,"<id>",null,null,0,[4,5,6,8],null,null,2,null,null,1,1,"<UUID>"]
        if not _NO_REMAP:
            headers["x-goog-ext-525001261-jspb"] = (
                '[1,null,null,null,"' + _IMAGE_MODEL_ID + '",null,null,0,'
                + _IMAGE_MODEL_CAPS + ',null,null,2,null,null,1,1,"' + req_uuid + '"]'
            )

        headers["x-goog-ext-73010989-jspb"] = "[0]"
        headers["x-goog-ext-73010990-jspb"] = "[0,0,0]"
        headers["x-goog-ext-525005358-jspb"] = json.dumps([req_uuid, 1])

        kwargs["headers"] = headers

        # Inject browser-compatible body params into f.req
        data = kwargs.get("data")
        if isinstance(data, dict) and "f.req" in data:
            try:
                outer = json.loads(data["f.req"])
                inner = json.loads(outer[1])
                # Force the captured browser values (overwrite: the library
                # pre-sets some of these to slow-path values).
                if not _NO_BODY:
                    for idx, val in _BROWSER_PARAMS.items():
                        if idx < len(inner):
                            inner[idx] = val
                # Sync UUID with header
                if len(inner) > 59:
                    inner[59] = req_uuid

                # Temporary (no-history) flag.
                if _temporary_mode:
                    if len(inner) > 45:
                        inner[45] = 1
                    else:
                        inner.extend([None] * (46 - len(inner)))
                        inner[45] = 1

                # Fix file_data format for edits:
                # Library:  [[[url], "name"]]
                # Browser:  [[[url, 1, null, "mime"], "name", null*6, [0]]]
                file_data = inner[0][3] if isinstance(inner[0], list) and len(inner[0]) > 3 else None
                if file_data and isinstance(file_data, list):
                    _MIME_MAP = {
                        ".png": "image/png", ".jpg": "image/jpeg",
                        ".jpeg": "image/jpeg", ".webp": "image/webp",
                        ".gif": "image/gif", ".bmp": "image/bmp",
                    }
                    for fd in file_data:
                        if isinstance(fd, list) and len(fd) == 2:
                            url_arr, filename = fd[0], fd[1]
                            if isinstance(url_arr, list) and len(url_arr) == 1:
                                ext = Path(filename).suffix.lower() if isinstance(filename, str) else ""
                                mime = _MIME_MAP.get(ext, "image/png")
                                fd[0] = [url_arr[0], 1, None, mime]
                                fd.extend([None, None, None, None, None, None, [0]])

                outer[1] = json.dumps(inner)
                data["f.req"] = json.dumps(outer)
                kwargs["data"] = data
                if _DEBUG_TIMING:
                    logger.info("[req] model_hdr=%s", headers.get("x-goog-ext-525001261-jspb"))
            except Exception as _e:
                if _DEBUG_TIMING:
                    logger.warning("[req] patch failed: %s", _e)

        return await _orig_request(method, url, **kwargs)

    http.request = patched_request
    logger.info("Patched GeminiClient with browser-compatible parameters")


def _handle_error(e: Exception) -> str:
    from gemini_webapi import AuthError, APIError
    from gemini_webapi.exceptions import (
        TimeoutError as GeminiTimeoutError,
        ImageGenerationError,
        TemporarilyBlockedError,
    )

    if isinstance(e, AuthError):
        return (
            "Error: Authentication failed. Cookies may have expired. "
            "Refresh GEMINI_PSID / GEMINI_PSIDTS from a logged-in Chrome session, then call reset."
        )
    if isinstance(e, ImageGenerationError):
        return (
            "Error: Image generation blocked for this account. This may be due to "
            "regional restrictions or account limitations — cookies alone cannot fix it."
        )
    if isinstance(e, TemporarilyBlockedError):
        return "Error: Gemini is throttling this account right now. Wait a few minutes and try again."
    if isinstance(e, GeminiTimeoutError):
        return "Error: Request timed out. Try again or simplify the prompt."
    if isinstance(e, APIError):
        return f"Error: Gemini API error — {e}"
    return f"Error: {type(e).__name__} — {e}"


def _with_aspect(prompt: str, aspect_ratio: Optional[str]) -> str:
    """Append a natural-language aspect hint (Nano Banana follows phrasing, not params)."""
    if not aspect_ratio:
        return prompt
    hint = _ASPECT_HINTS.get(aspect_ratio.strip(), aspect_ratio.strip())
    if not hint:
        return prompt
    return f"{prompt.rstrip()} ({hint})."


async def _cleanup_chat(
    client,
    cid: Optional[str],
    temporary: bool,
    keep_chat: bool,
) -> dict[str, Any]:
    """Return history status for a completed generation and delete when needed."""
    if temporary:
        return {"history": "not_saved"}
    if keep_chat:
        result: dict[str, Any] = {"history": "kept"}
        if cid:
            result["chat_id"] = cid
        return result
    if not cid:
        return {
            "history": "delete_failed",
            "delete_error": "No chat id was returned by Gemini.",
        }
    try:
        async with _image_lock:
            await client.delete_chat(cid)
        return {"history": "deleted"}
    except Exception as e:
        logger.warning("Chat cleanup failed for %s: %s", cid, type(e).__name__)
        return {
            "history": "delete_failed",
            "chat_id": cid,
            "delete_error": _handle_error(e),
        }


async def _generate(
    client,
    prompt: str,
    files: Optional[list[str]],
    output_dir: Optional[str],
    temporary: bool,
    keep_chat: bool,
) -> str:
    """Run one standalone generation, save outputs, and clean up its chat."""
    import time
    t0 = time.monotonic()
    try:
        # Resolve output directory: per-call param > IMAGES_DIR (respects GEMINI_OUTPUT_DIR)
        save_dir = Path(output_dir).expanduser().resolve() if output_dir else IMAGES_DIR

        # Validate input files
        resolved_files = []
        if files:
            for f in files:
                p = Path(f).expanduser().resolve()
                if not p.exists():
                    return f"Error: File not found — {p}"
                resolved_files.append(str(p))

        async with _image_lock:
            t = _stage("acquired image lock", t0)
            global _image_mode, _temporary_mode
            _image_mode = True
            _temporary_mode = temporary
            try:
                gen_coro = client.generate_content(
                    prompt, files=resolved_files or None
                )
                # Hard cap: never let the library's stall-retry loop run for
                # minutes when Gemini throttles the account. Fail fast instead.
                response = await asyncio.wait_for(gen_coro, timeout=GEN_TIMEOUT)
            except asyncio.TimeoutError:
                logger.warning("generate_content exceeded %.0fs cap — aborting", GEN_TIMEOUT)
                return (
                    f"Error: Gemini did not return an image within {GEN_TIMEOUT:.0f}s. Try again."
                )
            finally:
                _image_mode = False
                _temporary_mode = False
            _stage("generate_content returned", t)

            metadata = getattr(response, "metadata", None)
            conv_id = list(metadata[:3]) if metadata else None

        cid = conv_id[0] if conv_id and conv_id[0] else None

        from gemini_webapi.types import GeneratedImage

        # Only true generations count: when Gemini declines, response.images
        # may hold WebImage search results instead. Saving those as
        # "generated" would be misleading, so filter strictly.
        generated = [im for im in response.images if isinstance(im, GeneratedImage)]
        if not generated:
            await _cleanup_chat(client, cid, temporary, keep_chat)
            return response.text or "No images were generated. Try rephrasing your prompt."

        save_dir.mkdir(parents=True, exist_ok=True)
        saved = []

        for i, image in enumerate(generated):
            save_kwargs: dict[str, Any] = {"verbose": False}
            # full_size (native RPC upscale) exists on GeneratedImage only;
            # other image types save at preview resolution.
            if type(image).__name__ == "GeneratedImage":
                save_kwargs["full_size"] = not _SKIP_2X
            try:
                # Hard per-image cap so a stalled CDN fetch can never hang
                # the call forever.
                filepath = await asyncio.wait_for(
                    image.save(
                        path=str(save_dir),
                        # No suffix: the library adds a timestamp and the real
                        # extension from Content-Type. Temporary requests return
                        # opaque JPEGs; non-temporary requests return PNG for
                        # transparent images and JPEG otherwise.
                        filename=f"gemini_{i}",
                        **save_kwargs,
                    ),
                    timeout=DOWNLOAD_TIMEOUT,
                )
            except asyncio.TimeoutError:
                logger.warning("Image save exceeded %.0fs cap for image %d", DOWNLOAD_TIMEOUT, i)
                continue
            except Exception as save_err:
                logger.warning("Image save failed for %d: %s", i, save_err)
                continue
            t = _stage(f"download+save image {i}", t0)

            if not filepath:
                continue

            title = getattr(image, "title", None) or f"image_{i}"
            saved.append({"title": title, "path": filepath, "dir": str(save_dir)})

        cleanup = await _cleanup_chat(client, cid, temporary, keep_chat)
        result = {
            "text": response.text or "",
            "images_saved_to": str(save_dir),
            "images": saved,
            **cleanup,
        }
        return json.dumps(result, ensure_ascii=False, indent=2)

    except Exception as e:
        return _handle_error(e)


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------

@mcp.tool(
    name="generate_image",
    annotations=ToolAnnotations(
        title="Generate Image",
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=False,
        open_world_hint=True,
    ),
)
async def generate_image(
    prompt: str,
    ctx: Context,
    aspect_ratio: Optional[str] = None,
    temporary: bool = True,
    output_dir: Optional[str] = None,
    keep_chat: bool = False,
) -> str:
    """Generate a fresh standalone image from a text description with Nano Banana.

    Each call starts a new generation and does not continue an earlier chat.
    For revisions, rewrite the full prompt with the requested changes and call
    generate_image again. Use the saved result without extra candidate
    generation or subjective refinement; the user decides on further changes.
    Use edit_image only when the user explicitly asks to edit an existing image
    or names the edit tool.

    Images save to ~/Pictures/gemini/ by default (GEMINI_OUTPUT_DIR env var
    or output_dir param override).

    Args:
        prompt: Natural-language scene description (see skill prompting guide).
        aspect_ratio: 1:1 (default), 16:9, 9:16, 4:3, or 3:2.
        temporary: Default True: generate without saving to Gemini history.
            Temporary mode returns opaque, lower-quality JPEGs and ignores
            transparent-background requests. Set False for transparent
            backgrounds, cutouts, or final masters: transparent images save
            as RGBA PNG, opaque images as quality-100 JPEG. Non-temporary
            chats are deleted automatically after images are saved unless
            keep_chat is True.
        output_dir: Directory for saved images. Supports ~ and relative paths.
        keep_chat: Default False. Only applies when temporary is False. Keep
            the non-temporary chat in Gemini history instead of deleting it.

    Returns:
        JSON with saved image paths and a history field. chat_id is included
        only when history is "kept" or "delete_failed".
    """
    client = await _get_client(ctx)
    return await _generate(
        client,
        _with_aspect(prompt, aspect_ratio),
        files=None,
        output_dir=output_dir,
        temporary=temporary,
        keep_chat=keep_chat,
    )


@mcp.tool(
    name="delete_chat",
    annotations=ToolAnnotations(
        title="Delete Chat",
        read_only_hint=False,
        destructive_hint=True,
        idempotent_hint=True,
        open_world_hint=True,
    ),
)
async def delete_chat(cid: str, ctx: Context) -> str:
    """Delete a saved Gemini chat.

    generate_image and edit_image delete non-temporary chats automatically
    after saving images. Use this only as a fallback when a result reports
    history="delete_failed" (pass its chat_id), or to remove a chat saved with
    keep_chat=True.

    Args:
        cid: Chat id beginning with "c_", normally the chat_id returned by a
            previous image call.

    Returns:
        JSON confirming deletion or describing an error.
    """
    normalized = _normalize_cid(cid)
    if normalized is None:
        return json.dumps(
            {
                "deleted": False,
                "error": "Invalid cid. Pass the chat_id returned by an image call.",
            },
            ensure_ascii=False,
        )
    try:
        client = await _get_client(ctx)
        async with _image_lock:
            await client.delete_chat(normalized)
        return json.dumps({"deleted": True, "cid": normalized}, ensure_ascii=False)
    except Exception as e:
        return _handle_error(e)


@mcp.tool(
    name="edit_image",
    annotations=ToolAnnotations(
        title="Edit Image",
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=False,
        open_world_hint=True,
    ),
)
async def edit_image(
    paths: list[str],
    prompt: str,
    ctx: Context,
    aspect_ratio: Optional[str] = None,
    temporary: bool = True,
    output_dir: Optional[str] = None,
    keep_chat: bool = False,
) -> str:
    """Edit existing image file(s) with Nano Banana.

    Use only when the user explicitly asks to edit an existing image or names
    the edit tool. Do not use for feedback-based revisions or "try again"
    requests: rewrite the prompt and call generate_image instead, because
    editing degrades image quality.

    Args:
        paths: Local image file paths (at least one). Multiple allowed.
        prompt: Editing instruction (e.g. 'change the sky to sunset, keep
                everything else exactly the same').
        aspect_ratio: 1:1 (default), 16:9, 9:16, 4:3, or 3:2.
        temporary: Default True: edit without saving to Gemini history.
            Temporary mode returns opaque, lower-quality JPEGs and ignores
            transparent-background requests. Set False for transparent
            backgrounds, cutouts, or final masters: transparent images save
            as RGBA PNG, opaque images as quality-100 JPEG. Non-temporary
            chats are deleted automatically after images are saved unless
            keep_chat is True.
        output_dir: Directory for saved images. Supports ~ and relative paths.
        keep_chat: Default False. Only applies when temporary is False. Keep
            the non-temporary chat in Gemini history instead of deleting it.

    Returns:
        JSON with saved image paths and a history field. chat_id is included
        only when history is "kept" or "delete_failed".
    """
    if not paths:
        return "Error: edit_image needs at least one image path."
    client = await _get_client(ctx)
    return await _generate(
        client,
        _with_aspect(prompt, aspect_ratio),
        files=paths,
        output_dir=output_dir,
        temporary=temporary,
        keep_chat=keep_chat,
    )


@mcp.tool(
    name="status",
    annotations=ToolAnnotations(
        title="Cookie Status",
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    ),
)
async def status(ctx: Context) -> str:
    """Check whether the Gemini cookies are valid.

    Probes a fresh client with a short timeout — does not disturb the
    shared session. If this reports expired, refresh GEMINI_PSID /
    GEMINI_PSIDTS from a logged-in Chrome (devtools → Application →
    Cookies → gemini.google.com → __Secure-1PSID and __Secure-1PSIDTS).

    Returns:
        JSON with ok flag, auth source, and config summary.
    """
    from gemini_webapi import AuthError

    try:
        psid, psidts, jar = _resolve_cookies()
    except RuntimeError as e:
        return json.dumps({"ok": False, "reason": "missing", "detail": str(e)})

    source = "env" if os.environ.get("GEMINI_PSID") else "chrome"
    probe = None
    try:
        probe = await asyncio.wait_for(
            _init_client(
                psid,
                psidts,
                jar,
                int(os.environ.get("GEMINI_ACCOUNT_INDEX", "0")),
                timeout=60,
                watchdog_timeout=15,
                auto_refresh=False,
            ),
            timeout=90,
        )
        return json.dumps({
            "ok": True,
            "source": source,
            "cookies": {"psid": f"{len(psid)} chars", "psidts": f"{len(psidts)} chars"},
            "output_dir": str(IMAGES_DIR),
        })
    except AuthError:
        return json.dumps({
            "ok": False,
            "reason": "expired",
            "detail": (
                "Cookies rejected by Google. Refresh from a logged-in Chrome: "
                "devtools → Application → Cookies → https://gemini.google.com → "
                "copy __Secure-1PSID and __Secure-1PSIDTS into GEMINI_PSID / GEMINI_PSIDTS."
            ),
        })
    except Exception as e:
        return json.dumps({"ok": False, "reason": "probe_failed", "detail": f"{type(e).__name__}: {e}"})
    finally:
        if probe is not None:
            try:
                await probe.close()
            except Exception:
                pass


@mcp.tool(
    name="reset",
    annotations=ToolAnnotations(
        title="Reset Client",
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    ),
)
async def reset(ctx: Context) -> str:
    """Re-initialise the client (refresh cookies, clear state).

    Use after updating GEMINI_PSID / GEMINI_PSIDTS, or when calls fail
    with authentication errors.

    Returns:
        Confirmation message or error.
    """
    state = ctx.request_context.lifespan_context

    try:
        old = await _get_client(ctx)
        await old.close()
    except Exception:
        pass

    state["gemini_client"] = None
    try:
        psid, psidts, jar = _resolve_cookies()
        account_index = int(os.environ.get("GEMINI_ACCOUNT_INDEX", "0"))
        new_client = await _init_client(psid, psidts, jar, account_index)
        _patch_client(new_client)

        state["gemini_client"] = new_client
        state["client_error"] = None
        return "Client re-initialised with fresh cookies."
    except Exception as e:
        state["client_error"] = e
        return _handle_error(e)
