---
name: gemini-image
description: Use when the user asks to generate or edit an image, iterate on a generated visual, or use Gemini Nano Banana for image work.
---

# Gemini Image MCP

Use the `gemini-image` MCP server. If it is unavailable, report that; do not access browser cookies directly.

This file covers tools, modes, workflow, and cleanup. [image-prompting.md](references/image-prompting.md) covers prompt structure, ratios, style terms, revision prompts, and edit examples.

1. Call `gemini-image:generate_image` with a complete `prompt`, optional `aspect_ratio`, and `output_dir` for project assets. Each call is standalone.
2. Choose the mode:
   - Default `temporary: true` for quick opaque drafts: returns opaque, lower-quality JPEGs and ignores transparent-background requests; chat not saved.
   - `temporary: false` for transparent backgrounds, cutouts, and final masters: RGBA PNG for transparent output, quality-100 JPEG otherwise. The chat is deleted automatically after saving unless `keep_chat: true`.
3. For transparent output, verify the saved file is a `.png` with real alpha before using it. A `.jpg` means transparency failed; fix the mode or prompt and retry once.
4. Generate once and move on. Do not grade, critique, compare, refine, or re-roll for polish. After confirming the file was saved in the required format, report its path or use the image and continue. Leave quality decisions to the user.
5. For revisions, call `generate_image` again as a fresh generation with a rewritten prompt. Never reuse a chat or iterate without new user feedback.
6. Use `edit_image` only when the user explicitly asks to edit an existing image or names the edit tool. Never use it for feedback revisions, "try again", or style tweaks; editing degrades quality.
7. Results include `history`: `not_saved`, `deleted`, or `kept`. `keep_chat: true` returns `chat_id` and keeps the chat in Gemini history. If `history` is `delete_failed`, call `gemini-image:delete_chat` with `chat_id` as a fallback.

In OpenCode Code Mode, call tools through `execute`:

```js
// Opaque draft, no history.
await tools["gemini-image"]["generate_image"]({
  prompt: "A studio photo of a red ceramic mug on a warm gray background.",
  aspect_ratio: "4:3",
});

// Transparent/final asset, full quality with automatic chat cleanup.
await tools["gemini-image"]["generate_image"]({
  prompt: "A matte teal ceramic mug, isolated on a transparent background.",
  aspect_ratio: "1:1",
  temporary: false,
  output_dir: "/absolute/path/to/assets",
});
```

On authentication errors, call `gemini-image:status`; if the session needs refreshing, relay its instructions and call `gemini-image:reset` after the user refreshes it. Do not ask for passwords or cookie values.
