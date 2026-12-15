# AGENTS.md

Python 3.11+ MCP stdio server for Gemini image generation and editing. Use uv
and the upstream HanaokaYuzu Gemini-API 2.x integration, not the xob0t fork.

- Install with `uv sync`. Run with `uv run gemini-image-mcp`.
- Run `uv run pyright`. No automated tests, lint, or format command is
  configured. Do not use live account credentials for routine verification.
- Keep stdout reserved for MCP protocol messages and log to stderr. Never
  log session cookie values. Forward the full Chrome cookie jar for
  `.google.com`, `gemini.google.com` and `.gemini.google.com`; Google answers
  a jar pruned to PSID/PSIDTS with HTTP 400. Keep exact domain matching
  despite the browser cookie library's substring matching.
- Initialise the Gemini client in the background. MCP startup must not wait
  on Google, or clients time out and report the server as failed.
- Preserve request patching and generation serialization in
  `src/gemini_webapi_image_mcp/server.py`. Use upstream image parsing and
  full-size downloads; do not reintroduce the sister repo's manual token/RPC path.
- Keep both image tools temporary by default. Tool registration or a successful
  auth probe does not verify image bytes were saved. Error 1096 can occur even
  on unpatched requests, so isolate account issues before changing the patch.
- Gemini's temporary path returns opaque, lower-quality JPEGs and ignores
  transparent-background requests. Transparent PNG output requires
  `temporary=False`. Non-temporary chats are deleted automatically after images
  are saved unless `keep_chat=True`; `delete_chat` is a fallback for
  `delete_failed` or kept chats. Keep the temporary flag set inside
  `_image_lock` alongside `_image_mode` so concurrent mixed-mode calls cannot
  cross-contaminate.
- Every image call is standalone: do not restore `conversation_id` inputs or
  `start_chat`. Revisions rewrite the prompt and call `generate_image` again;
  `edit_image` is only for explicit edit requests, not iterative refinement.
