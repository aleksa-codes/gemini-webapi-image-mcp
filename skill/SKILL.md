---
name: gemini-image
description: Use when the user asks to generate or edit an image, iterate on a generated visual, or use Gemini Nano Banana for image work.
---

# Gemini Image MCP

Use the `gemini-image` MCP server. If the tools are not available, report that
instead of trying to access browser cookies directly.

1. For a new image, call `gemini-image:generate_image` with a `prompt`. To
   edit an existing image, call `gemini-image:edit_image` with the prompt
   and at least one source in `paths`. Use the bundled
   [prompting reference](references/image-prompting.md) for complex briefs.
2. Pass `aspect_ratio` separately when specified. Set `output_dir` when
   saving project assets to a specific directory.
3. Choose the mode:
   - Keep `temporary` at its default (`true`) for quick opaque drafts. Gemini's
     temporary path keeps the chat out of history, but returns opaque,
     lower-quality JPEGs and ignores transparent-background requests.
   - Pass `temporary: false` for transparent backgrounds, cutouts, or final
     image masters. Transparent outputs save as RGBA PNG, opaque outputs as
     quality-100 JPEG, and the chat is saved to Gemini history.
4. For transparent images, ask for a transparent background in the prompt and
   verify the saved file is a `.png` with a real alpha channel before reporting
   success. A `.jpg` result means transparency was not produced; check the
   prompt and mode before retrying.
5. Reuse a returned `conversation_id` for follow-up refinements. When a
   `temporary: false` result is final and you no longer need the conversation,
   call `gemini-image:delete_chat` with `cid` set to `conversation_id[0]`
   unless the user asked to keep the chat in Gemini history.
6. Report the resulting image path.

In OpenCode Code Mode, call the tools through `execute`:

```js
// Quick opaque draft, not saved to Gemini history.
await tools["gemini-image"]["generate_image"]({
  prompt: "A studio photo of a red ceramic mug on a warm gray background.",
  aspect_ratio: "4:3",
});

// Transparent asset: keep the chat while refining, then delete it when final.
const result = await tools["gemini-image"]["generate_image"]({
  prompt: "A matte teal ceramic mug, isolated on a transparent background.",
  aspect_ratio: "1:1",
  temporary: false,
  output_dir: "/absolute/path/to/assets",
});
const data = JSON.parse(result.result);
// Check that data.images[0].path ends in .png and has a real alpha channel.
await tools["gemini-image"]["delete_chat"]({ cid: data.conversation_id[0] });
```

On authentication errors, call `gemini-image:status`. If it reports that
the session needs refreshing, relay its instructions and call
`gemini-image:reset` after the user refreshes it. Do not ask for passwords
or cookie values.
