# 美術風格

[English](../art-direction.md) · **繁體中文** · [简体中文](../zh-CN/art-direction.md)

Apsor 檔案館自己的美術長什麼樣子、每件作品放在哪裡，以及產出它們的提示詞。這裡的一切都是專案自己的作品；保留提示詞，是為了日後能用同一種筆觸重新生成或延伸。

## 視覺語言

- **無臉的瓷偶球體關節圖書館員。**臉是一個空白、光滑的瓷質橢圓：沒有眼睛、鼻子、嘴巴。膝、肘、腕可見關節。
- **他們自由站立。**沒有線、繩、金屬絲或操控桿，頭上與肩上也沒有黃銅環。他們自己行動。
- **色調。**溫暖的羊皮紙與棕褐色，搭配酒紅與古金色點綴。
- **場景。**哥德式圖書館建築、攀爬的常春藤與淡色玫瑰、燭光，以及光束中的塵埃。
- **圖中不放文字。**不放文字、字母、標誌或浮水印。使用者讀到的每個字都是介面文案，從不屬於圖片。

## 角色陣容

六位圖書館員，依顯示順序排列。Vellum 是預設角色，也是擁有者的原創角色；其餘五位以她為基礎設計。

| id | 名稱 | 性別呈現 | 主色 | 招牌道具 |
|---|---|---|---|---|
| `vellum` | Vellum | 女 | `#c9a24a` | 鍍金的書；擁有者的原創角色 |
| `atlas` | Atlas | 男 | `#3f6fa8` | 渾天儀、捲起的地圖 |
| `herbaria` | Herbaria | 女 | `#6f8f4e` | 植物標本夾、放大鏡 |
| `horologe` | Horologe | 男 | `#b8733a` | 黃銅齒輪、懷錶、檔案鑰匙 |
| `nocturne` | Nocturne | 女 | `#7a5fb0` | 提燈、星圖 |
| `quill` | Quill | 男 | `#9e3b3b` | 羽毛筆、墨水瓶、卷軸 |

每位角色的設計（髮型、服裝、道具）都寫在 `characters.json`。

## 每件作品放在哪裡

| 作品 | 位置 | 用途 |
|---|---|---|
| 立繪 | `frontend/public/companions/<id>/<action>.avif` | 384x576 透明姿勢，每個代理狀態一張，顯示在對話旁；動畫動作有三格 |
| 頭像 | `frontend/public/companions/<id>/portrait.avif` | 192x192 頭肩裁切，用於夥伴選擇器 |
| 世界插畫 | `frontend/public/companions/world/` | 「關於」與夥伴頁面：`illusory-door`、`first-door`、`dinner-of-recipes`，各有 32 px 的模糊預載圖 |
| 登入封面 | `frontend/public/auth/library-cover*.avif` | 登入、首次設定與變更密碼畫面的背景 |
| 應用程式圖示與社群預覽 | `frontend/public/favicon.ico`、`icon-*.png`、`apple-touch-icon.png`、`docs/assets/avatar.png`、`docs/assets/social-preview.png` | 由 `icons.py` 依專屬的 Vellum 半身像製作 |

各資料夾的細節（檔案結構、manifest、影格限制）見 `frontend/public/companions/README.md` 與 `frontend/public/auth/README.md`。

## 提示詞如何組成

所有提示詞都在 `frontend/scripts/companion/characters.json`。

- **立繪。**共用的 `style` 字串，加上角色的 `design`，再加上每個動作的姿勢文字。`base` 依擁有者的參考圖重繪角色；`poses` 再從核可的基底圖編輯出每個姿勢，並以原始參考圖與可選的核可錨點姿勢作為額外參考。
- **圖示。**一段 `icon` 提示詞，搭配 Vellum 的參考圖。
- **世界插畫。**`world` 之下各有一段提示詞，以兩張核可的夥伴姿勢作為風格參考。原始提示詞沒有保存下來；現存的是重建版（`"reconstructed": true`），重新生成的結果會相似，但不會與已提交的作品相同。
- **登入封面。**`cover` 之下一段提示詞，以 Vellum 的 `greet` 姿勢（角色）與 `world/first-door`（色調與繪畫風格）作為參考。它與製作已提交圖片的腳本逐字相同。

## 提示詞本身

提示詞維持英文，因為模型讀的是英文。

共用風格，附加在每個立繪提示詞之後：

```text
Highly detailed anime illustration, full-body standing character art (tachie), crisp clean line art, soft cel shading with painterly fabric detail, same rendering style and line quality as the reference image. The character is a faceless ball-jointed doll who moves freely on its own (never a puppet): the face is a completely blank smooth porcelain oval with NO eyes, NO mouth, NO nose, NO facial features at all. Visible doll joints at knees, elbows and wrists. No rings, eyelets, loops or hooks on top of the head or on the shoulders. Never draw puppet strings, threads, wires, or a control bar. Fully transparent background, no floor, no shadow on the ground, no text, no letters, no watermark, no frame. The whole body from the top of the head to the soles of the shoes is visible and centered, with empty margin around it.
```

登入封面提示詞：

```text
Wide cinematic illustration for the sign-in screen of a private memory archive called Apsor Archive. Same hand-painted style, warm parchment and sepia palette, burgundy and antique gold accents as the second reference image. Interior of a vast, quiet gothic library hall at golden hour: towering carved wooden bookshelves rising into soft haze, rolling ladders, a long reading table with an open ledger, scattered warm candlelight, dust motes in tall beams of light from a great arched window, climbing ivy and pale roses on stone columns. On the left third stands the faceless porcelain ball-jointed librarian from the first reference image (blank porcelain face with no eyes, nose or mouth, silver hair, black and gold layered coat with book-spine trim, white ruffled cuffs, holding a gilded book), turned slightly toward the viewer with a calm welcoming gesture, as a keeper who carries memories forward. No strings, no rings on the head or shoulders. Generous calm space in the right half of the image (soft-focus shelves and light) so text and a sign-in card can sit on top. No text, no letters, no logo, no watermark.
```

圖示、六位角色的設計、十六個姿勢文字與三段世界插畫提示詞，都在 `frontend/scripts/companion/characters.json`。

## 重新生成流程

```bash
export COMPANION_WORK_DIR=/path/outside/repo COMPANION_OPENAI_ENV=.secrets/openai_image.env
gen="uv run --no-project --with httpx --with pillow python frontend/scripts/companion/generate.py"

$gen world --n 2                  # 三張全部，或 --only first-door
$gen cover --n 3                  # 候選圖在 $COMPANION_WORK_DIR/cover
```

立繪、圖示與遮罩修補使用 `base`、`poses`、`icon`、`fix`；完整順序見 companions README。

- **候選圖。**每件作品生成兩到三張，用眼睛挑選。原始檔放在 `COMPANION_WORK_DIR`，它必須在儲存庫之外。
- **修補。**要修補單一區域（多出的環、污點），用 `fix` 搭配遮罩。遮罩之外的一切保留來源內容，遮罩內的 alpha 則限制在來源範圍內，避免模型的灰色填充增加不透明像素。
- **動畫。**影格不是生成的：因為影像模型會重畫整個人物，所以由 `postprocess.py` 以像素鎖定的扭轉從核可的姿勢推導。
- **轉檔。**用 Pillow 匯出 AVIF。立繪每格至多 25 KB；世界插畫寬至多 1280 px、至多 60 KB；封面為 1536x1024 加一份 768x512。每張大圖都有一張極小的模糊預載圖。
- **檢查。**提交前檢查成品有沒有臉、環、線，以及任何多餘的文字。

## 金鑰處理

API 金鑰只放在未納入版本控制的 `.secrets/openai_image.env`，由 `generate.py` 讀取。絕不提交它，也不要貼進提示詞、記錄檔、issue 或對話，或寫在命令列。原始候選圖與參考圖轉檔都留在儲存庫之外。

## 來源與原則

美術以 OpenAI 影像模型（`gpt-image-2.6-sunburst`，影像編輯端點）依專案擁有者自己的無臉圖書館員參考圖生成。只使用專案自己的參考圖。絕不餵入其他作品的角色、美術或風格樣本，也不在提示詞中描述在世的藝術家或既有角色。
