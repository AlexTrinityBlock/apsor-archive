# Sign-in cover

`library-cover.avif` (1536×1024), `library-cover-768.avif` (768×512), and
`library-cover-placeholder.avif` (48×32, blurred) are the background of the
sign-in, first-run setup, and change-password screens (`AuthFrame`).

## Provenance

Generated with an OpenAI image model (`gpt-image-2.6-sunburst`, image edit
endpoint) from two project references: Vellum's `greet` pose
(`../companions/vellum/greet.avif`) for the faceless librarian and
`../companions/world/first-door.avif` for the palette and painting style. Three
candidates were made; the one where the librarian gestures toward the sign-in
card was chosen by the owner. The images were converted to AVIF with Pillow.

## Regenerating

The prompt, size, and references are the `cover` entry of
`frontend/scripts/companion/characters.json` (verbatim from the original run).
With `COMPANION_WORK_DIR` and `COMPANION_OPENAI_ENV` set as in
`../companions/README.md`:

```bash
uv run --no-project --with httpx --with pillow python frontend/scripts/companion/generate.py cover --n 3
```

Candidates land in `$COMPANION_WORK_DIR/cover/cover-<k>.png`; pick by eye and
convert to AVIF with Pillow (1536x1024, 768x512, and the 48x32 blurred
placeholder). See [docs/art-direction.md](../../../docs/art-direction.md).
