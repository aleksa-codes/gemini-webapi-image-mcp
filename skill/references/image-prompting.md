# Image Prompting Guide

Prompt craft for the `gemini-image` skill. Tool usage, modes, workflow, and cleanup live in [SKILL.md](../SKILL.md).

Gemini understands intent, physics, and composition. Prompt naturally.

## Core Rules

### 1. Natural Language, Not Tags
Write full sentences describing the scene.

Bad: "cool car, neon, city, night, 8k, ultra realistic"
Good: "A cinematic wide shot of a futuristic sports car speeding through a rainy Tokyo street at night. Neon signs reflect off wet pavement and metallic chassis."

### 2. Be Specific

| Element | Vague | Specific |
|---------|-------|----------|
| Subject | "a woman" | "sophisticated elderly woman in vintage Chanel-style suit" |
| Material | "shiny" | "brushed steel with matte finish" |
| Color | "dark green" | "#0d3d2d deep emerald" |
| Position | "on the right" | "right third, bleeding off edge" |
| Lighting | "good lighting" | "golden hour backlight, rim lighting on hair" |

### 3. Provide Context
Context shapes the model's decisions:
- "for a Brazilian gourmet cookbook" -> professional plating, shallow DOF
- "for an executive strategy presentation" -> corporate aesthetic, clean
- "for a children's educational app" -> friendly, colorful, rounded shapes

### 4. Quote Text Exactly
Text to render goes in quotes with styling:
- `"Revenue Growth"` in bold, white, upper third
- `"Start Free Trial"` in extra bold, #3b82f6, centered

### 5. Write Complete Revision Prompts
A revision prompt must be standalone: keep the earlier requirements and add the new ones; do not send only the difference.

Example: the first prompt was "A matte red mug on a warm gray background, studio light from the left" and the user asks for a teal mug on a cream background. Send:

"A matte teal ceramic mug on a warm cream background, studio light from the left, centered, no text."

## Prompt Template

```
Create a [TYPE] for [CONTEXT].

Background: [Description with hex colors]. [Atmospheric effects].

[HERO ELEMENT]:
[Detailed description: position, lighting, angle, materials]

Typography:
Line 1: "[TEXT]" in [weight], [color], [size], [position]
Line 2: "[TEXT]" in [weight], [color], [size], [position]

[ADDITIONAL ELEMENTS]

Mood: [Emotional descriptor]
```

## Aspect Ratios

| Ratio | Use |
|-------|-----|
| 1:1 | Social media, avatars (default) |
| 16:9 | Presentations, headers, thumbnails |
| 9:16 | Stories, vertical banners |
| 4:3 | Blog images, cards |

## Transparent Backgrounds

Describe the cutout explicitly: "fully transparent background with real alpha transparency, no backdrop, no floor, no checkerboard". Leave clear space around the subject so its edges stay clean.

## Style Vocabulary

- **Photography:** cinematic, editorial, documentary, street photography; shallow DOF, bokeh, tilt-shift; golden hour, blue hour, overcast, dramatic single source.
- **Art styles:** oil painting, watercolor, gouache, ink wash; digital art, concept art, matte painting; isometric 3D, low poly, voxel art.
- **Materials:** brushed steel, polished chrome, matte ceramic; frosted glass, iridescent acrylic, velvet; weathered wood, aged leather, raw concrete.
- **Atmosphere:** volumetric fog, lens flare, light rays; rain reflections, dust particles, steam; neon glow, bioluminescence, aurora.

## Edit Prompt Examples

For explicit edit requests, pass source images in `paths` and refer to them by order.

- **Match existing style:** `[Source image]` Create content following this exact layout and style. Replace `[ELEMENT]` with `[NEW CONTENT]`. Keep colors, typography, composition.
- **Keep face, change scene:** `[Source portrait]` Use this person's face. Keep features exactly the same. Change: `[expression/pose/setting]`.
- **Product in new context:** `[Source product photo]` Place this product in `[NEW CONTEXT]`. Match lighting and perspective.
- **Combine multiple references:** pass each image separately in `paths`; then reference them by order. `[Source face, then outfit reference, then background]` Face from first image, outfit style from second, setting from third.

## Complex Scenes: JSON Structure

For scenes with 5+ detailed elements, use JSON in the prompt:

```json
{
  "subject": {"description": "main subject", "expression": "emotion/pose", "clothing": {"top": "...", "bottom": "..."}},
  "photography": {"angle": "eye-level", "shot_type": "waist-up"},
  "background": {"setting": "location", "lighting": "soft natural", "atmosphere": "volumetric fog"}
}
```

## Anti-Patterns

- Tag soup: "cool, modern, 4k, ultra HD, masterpiece"
- Vague colors: "dark green" -> use hex #228b22
