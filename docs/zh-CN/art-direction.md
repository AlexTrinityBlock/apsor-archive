# 美术风格

[English](../art-direction.md) · [繁體中文](../zh-TW/art-direction.md) · **简体中文**

Apsor 档案馆自己的美术长什么样子、每件作品放在哪里，以及产出它们的提示词。这里的一切都是项目自己的作品；保留提示词，是为了日后能用同一种笔触重新生成或延伸。

## 视觉语言

- **无脸的瓷偶球体关节图书馆员。**脸是一个空白、光滑的瓷质椭圆：没有眼睛、鼻子、嘴巴。膝、肘、腕可见关节。
- **他们自由站立。**没有线、绳、金属丝或操控杆，头上与肩上也没有黄铜环。他们自己行动。
- **色调。**温暖的羊皮纸与棕褐色，搭配酒红与古金色点缀。
- **场景。**哥特式图书馆建筑、攀爬的常春藤与淡色玫瑰、烛光，以及光束中的尘埃。
- **图中不放文字。**不放文字、字母、标志或水印。用户读到的每个字都是界面文案，从不属于图片。

## 角色阵容

六位图书馆员，按显示顺序排列。Vellum 是默认角色，也是所有者的原创角色；其余五位以她为基础设计。

| id | 名称 | 性别呈现 | 主色 | 标志道具 |
|---|---|---|---|---|
| `vellum` | Vellum | 女 | `#c9a24a` | 镀金的书；所有者的原创角色 |
| `atlas` | Atlas | 男 | `#3f6fa8` | 浑天仪、卷起的地图 |
| `herbaria` | Herbaria | 女 | `#6f8f4e` | 植物标本夹、放大镜 |
| `horologe` | Horologe | 男 | `#b8733a` | 黄铜齿轮、怀表、档案钥匙 |
| `nocturne` | Nocturne | 女 | `#7a5fb0` | 提灯、星图 |
| `quill` | Quill | 男 | `#9e3b3b` | 羽毛笔、墨水瓶、卷轴 |

每位角色的设计（发型、服装、道具）都写在 `characters.json`。

## 每件作品放在哪里

| 作品 | 位置 | 用途 |
|---|---|---|
| 立绘 | `frontend/public/companions/<id>/<action>.avif` | 384x576 透明姿势，每个代理状态一张，显示在对话旁；动画动作有三帧 |
| 头像 | `frontend/public/companions/<id>/portrait.avif` | 192x192 头肩裁切，用于伙伴选择器 |
| 世界插画 | `frontend/public/companions/world/` | “关于”与伙伴页面：`illusory-door`、`first-door`、`dinner-of-recipes`，各有 32 px 的模糊预载图 |
| 登录封面 | `frontend/public/auth/library-cover*.avif` | 登录、首次设置与更改密码画面的背景 |
| 应用图标与社交预览 | `frontend/public/favicon.ico`、`icon-*.png`、`apple-touch-icon.png`、`docs/assets/avatar.png`、`docs/assets/social-preview.png` | 由 `icons.py` 依专属的 Vellum 半身像制作 |

各文件夹的细节（文件结构、manifest、帧限制）见 `frontend/public/companions/README.md` 与 `frontend/public/auth/README.md`。

## 提示词如何组成

所有提示词都在 `frontend/scripts/companion/characters.json`。

- **立绘。**共用的 `style` 字符串，加上角色的 `design`，再加上每个动作的姿势文字。`base` 依所有者的参考图重绘角色；`poses` 再从核可的基底图编辑出每个姿势，并以原始参考图与可选的核可锚点姿势作为额外参考。
- **图标。**一段 `icon` 提示词，搭配 Vellum 的参考图。
- **世界插画。**`world` 之下各有一段提示词，以两张核可的伙伴姿势作为风格参考。原始提示词没有保存下来；现存的是重建版（`"reconstructed": true`），重新生成的结果会相似，但不会与已提交的作品相同。
- **登录封面。**`cover` 之下一段提示词，以 Vellum 的 `greet` 姿势（角色）与 `world/first-door`（色调与绘画风格）作为参考。它与制作已提交图片的脚本逐字相同。

## 提示词本身

提示词保持英文，因为模型读的是英文。

共用风格，附加在每个立绘提示词之后：

```text
Highly detailed anime illustration, full-body standing character art (tachie), crisp clean line art, soft cel shading with painterly fabric detail, same rendering style and line quality as the reference image. The character is a faceless ball-jointed doll who moves freely on its own (never a puppet): the face is a completely blank smooth porcelain oval with NO eyes, NO mouth, NO nose, NO facial features at all. Visible doll joints at knees, elbows and wrists. No rings, eyelets, loops or hooks on top of the head or on the shoulders. Never draw puppet strings, threads, wires, or a control bar. Fully transparent background, no floor, no shadow on the ground, no text, no letters, no watermark, no frame. The whole body from the top of the head to the soles of the shoes is visible and centered, with empty margin around it.
```

登录封面提示词：

```text
Wide cinematic illustration for the sign-in screen of a private memory archive called Apsor Archive. Same hand-painted style, warm parchment and sepia palette, burgundy and antique gold accents as the second reference image. Interior of a vast, quiet gothic library hall at golden hour: towering carved wooden bookshelves rising into soft haze, rolling ladders, a long reading table with an open ledger, scattered warm candlelight, dust motes in tall beams of light from a great arched window, climbing ivy and pale roses on stone columns. On the left third stands the faceless porcelain ball-jointed librarian from the first reference image (blank porcelain face with no eyes, nose or mouth, silver hair, black and gold layered coat with book-spine trim, white ruffled cuffs, holding a gilded book), turned slightly toward the viewer with a calm welcoming gesture, as a keeper who carries memories forward. No strings, no rings on the head or shoulders. Generous calm space in the right half of the image (soft-focus shelves and light) so text and a sign-in card can sit on top. No text, no letters, no logo, no watermark.
```

图标、六位角色的设计、十六个姿势文字与三段世界插画提示词，都在 `frontend/scripts/companion/characters.json`。

## 重新生成流程

```bash
export COMPANION_WORK_DIR=/path/outside/repo COMPANION_OPENAI_ENV=.secrets/openai_image.env
gen="uv run --no-project --with httpx --with pillow python frontend/scripts/companion/generate.py"

$gen world --n 2                  # 三张全部，或 --only first-door
$gen cover --n 3                  # 候选图在 $COMPANION_WORK_DIR/cover
```

立绘、图标与遮罩修补使用 `base`、`poses`、`icon`、`fix`；完整顺序见 companions README。

- **候选图。**每件作品生成两到三张，用眼睛挑选。原始文件放在 `COMPANION_WORK_DIR`，它必须在仓库之外。
- **修补。**要修补单个区域（多出的环、污点），用 `fix` 搭配遮罩。遮罩之外的一切保留来源内容，遮罩内的 alpha 则限制在来源范围内，避免模型的灰色填充增加不透明像素。
- **动画。**帧不是生成的：因为图像模型会重画整个人物，所以由 `postprocess.py` 以像素锁定的扭转从核可的姿势推导。
- **转换。**用 Pillow 导出 AVIF。立绘每帧至多 25 KB；世界插画宽至多 1280 px、至多 60 KB；封面为 1536x1024 加一份 768x512。每张大图都有一张极小的模糊预载图。
- **检查。**提交前检查成品有没有脸、环、线，以及任何多余的文字。

## 密钥处理

API 密钥只放在未纳入版本控制的 `.secrets/openai_image.env`，由 `generate.py` 读取。绝不提交它，也不要贴进提示词、日志、issue 或对话，或写在命令行。原始候选图与参考图转换都留在仓库之外。

## 来源与原则

美术以 OpenAI 图像模型（`gpt-image-2.6-sunburst`，图像编辑端点）依项目所有者自己的无脸图书馆员参考图生成。只使用项目自己的参考图。绝不喂入其他作品的角色、美术或风格样本，也不在提示词中描述在世的艺术家或既有角色。
