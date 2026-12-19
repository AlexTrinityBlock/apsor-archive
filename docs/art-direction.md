# Art direction

**English** · [繁體中文](zh-TW/art-direction.md) · [简体中文](zh-CN/art-direction.md)

How Apsor Archive's own art looks, where each piece lives, and the prompts that
produced it. Everything here is the project's own work; the prompts are kept so
the art can be regenerated or extended in the same hand.

## Visual language

- **Faceless porcelain ball-jointed librarians.** The face is a blank, smooth
  porcelain oval: no eyes, no nose, no mouth. Joints show at the knees, elbows,
  and wrists.
- **They stand free.** No strings, threads, wires, or control bar, and no brass
  rings on the head or shoulders. They move on their own.
- **Palette.** Warm parchment and sepia, with burgundy and antique gold accents.
- **Setting.** Gothic library architecture, climbing ivy and pale roses,
  candlelight, and dust motes in beams of light.
- **No text in art.** No text, letters, logos, or watermarks. Every word the
  user reads is interface copy, never part of an image.

## The cast

Six librarians, listed in display order. Vellum is the default and the owner's
original character; the other five were designed from her.

| id | Name | Presentation | Accent | Signature props |
|---|---|---|---|---|
| `vellum` | Vellum | female | `#c9a24a` | gilded book; the owner's original character |
| `atlas` | Atlas | male | `#3f6fa8` | armillary globe, rolled maps |
| `herbaria` | Herbaria | female | `#6f8f4e` | herbarium folio, loupe |
| `horologe` | Horologe | male | `#b8733a` | brass gears, pocket watch, archive keys |
| `nocturne` | Nocturne | female | `#7a5fb0` | lantern, star chart |
| `quill` | Quill | male | `#9e3b3b` | feather quill, inkwell, scroll |

Each design (hair, costume, props) is written in `characters.json`.

## Where each piece lives

| Art | Location | Use |
|---|---|---|
| Sprites | `frontend/public/companions/<id>/<action>.avif` | 384x576 transparent poses, one per agent state, shown beside the chat; animated actions have three frames |
| Portraits | `frontend/public/companions/<id>/portrait.avif` | 192x192 head-and-shoulders crop for the companion picker |
| World illustrations | `frontend/public/companions/world/` | About and companion pages: `illusory-door`, `first-door`, `dinner-of-recipes`, each with a 32 px blur-up placeholder |
| Sign-in cover | `frontend/public/auth/library-cover*.avif` | background of the sign-in, first-run setup, and change-password screens |
| App icon and social preview | `frontend/public/favicon.ico`, `icon-*.png`, `apple-touch-icon.png`, `docs/assets/avatar.png`, `docs/assets/social-preview.png` | built by `icons.py` from a dedicated Vellum bust |

The per-folder details (file layout, manifest, frame limits) are in
`frontend/public/companions/README.md` and `frontend/public/auth/README.md`.

## How prompts are built

All prompts live in `frontend/scripts/companion/characters.json`.

- **Sprites.** The shared `style` string, plus the character's `design`, plus a
  per-action pose text. `base` redraws a character from the owner's reference;
  `poses` then edits each pose from the approved base, with the original
  reference and an optional approved anchor pose as extra references.
- **Icon.** One `icon` prompt, with Vellum's reference.
- **World illustrations.** One prompt each under `world`, with two approved
  companion poses as style references. The original prompts were not kept; the
  stored ones are reconstructed (`"reconstructed": true`), so a new generation
  will resemble but not match the committed art.
- **Sign-in cover.** One prompt under `cover`, with Vellum's `greet` pose (the
  character) and `world/first-door` (palette and painting style). It is verbatim
  from the script that made the committed image.

## The prompts

Prompts stay in English because the model reads English.

The shared style, appended to every sprite prompt:

```text
Highly detailed anime illustration, full-body standing character art (tachie), crisp clean line art, soft cel shading with painterly fabric detail, same rendering style and line quality as the reference image. The character is a faceless ball-jointed doll who moves freely on its own (never a puppet): the face is a completely blank smooth porcelain oval with NO eyes, NO mouth, NO nose, NO facial features at all. Visible doll joints at knees, elbows and wrists. No rings, eyelets, loops or hooks on top of the head or on the shoulders. Never draw puppet strings, threads, wires, or a control bar. Fully transparent background, no floor, no shadow on the ground, no text, no letters, no watermark, no frame. The whole body from the top of the head to the soles of the shoes is visible and centered, with empty margin around it.
```

The sign-in cover prompt:

```text
Wide cinematic illustration for the sign-in screen of a private memory archive called Apsor Archive. Same hand-painted style, warm parchment and sepia palette, burgundy and antique gold accents as the second reference image. Interior of a vast, quiet gothic library hall at golden hour: towering carved wooden bookshelves rising into soft haze, rolling ladders, a long reading table with an open ledger, scattered warm candlelight, dust motes in tall beams of light from a great arched window, climbing ivy and pale roses on stone columns. On the left third stands the faceless porcelain ball-jointed librarian from the first reference image (blank porcelain face with no eyes, nose or mouth, silver hair, black and gold layered coat with book-spine trim, white ruffled cuffs, holding a gilded book), turned slightly toward the viewer with a calm welcoming gesture, as a keeper who carries memories forward. No strings, no rings on the head or shoulders. Generous calm space in the right half of the image (soft-focus shelves and light) so text and a sign-in card can sit on top. No text, no letters, no logo, no watermark.
```

The icon, the six character designs, the sixteen pose texts, and the three world
prompts are in `frontend/scripts/companion/characters.json`.

## Regeneration workflow

```bash
export COMPANION_WORK_DIR=/path/outside/repo COMPANION_OPENAI_ENV=.secrets/openai_image.env
gen="uv run --no-project --with httpx --with pillow python frontend/scripts/companion/generate.py"

$gen world --n 2                  # all three, or --only first-door
$gen cover --n 3                  # candidates in $COMPANION_WORK_DIR/cover
```

Sprites, icon, and masked fixes use `base`, `poses`, `icon`, and `fix`; see the
companions README for the full sequence.

- **Candidates.** Make two or three per piece and pick by eye. Raw files go to
  `COMPANION_WORK_DIR`, which must be outside the repository.
- **Fixes.** To repair one region (a stray ring, a smudge), use `fix` with a
  mask. Keep everything outside the mask from the source, and clamp alpha inside
  it to the source so a model's grey fill cannot add opaque pixels.
- **Animation.** Frames are not generated: `postprocess.py` derives them from the
  approved pose with pixel-locked warps, because an image model redraws the whole
  figure.
- **Conversion.** Export to AVIF with Pillow. Sprite frames are at most 25 KB;
  world images at most 1280 px wide and 60 KB; the cover is 1536x1024 plus a
  768x512 version. Every large image has a tiny blurred placeholder.
- **Review.** Check the result for faces, rings, strings, and any stray text
  before committing.

## Key handling

The API key lives only in the untracked `.secrets/openai_image.env`, read by
`generate.py`. Never commit it, paste it into a prompt, a log, an issue, or a
chat, or put it in a command line. Raw candidates and reference conversions stay
outside the repository.

## Provenance and the rule

The art was generated with an OpenAI image model (`gpt-image-2.6-sunburst`,
image edit endpoint) from the project owner's own faceless librarian reference.
Use only the project's own references. Never feed in another work's characters,
art, or style samples, and never describe a living artist or an existing
character in a prompt.
