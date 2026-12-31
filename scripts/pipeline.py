import asyncio
import io
import json
import os
import subprocess
import time
import urllib.parse
import wave
from pathlib import Path

from bs4 import BeautifulSoup
from google import genai
from google.genai import types
from gtts import gTTS
from playwright.async_api import async_playwright
import requests

ROOT_DIR = Path(__file__).resolve().parent.parent
TOPICS_FILE = ROOT_DIR / "topics.json"
WORK_DIR = ROOT_DIR / "build_output"

MASTER_RULES = """
ต่อจากโปรเจกต์เดิมของช่อง WORKiT (ซีรีส์ Motion Infographic แนวตั้ง 9:16 • 1080x1920 • 60 FPS) โดยยึดตามกติกาเหล่านี้ทุกครั้ง:
1. ภาพและสี: 8K Chaos V-Ray Isometric 3D + Zero-Flicker Hardware Z-Buffer บนฉากสว่างสะอาดตา (#FFFFFF / #F8FAFC ถึง #E8F1FC) ตัวอักษร #0F172A กฎเหล็กสีวัตถุจริงตามธรรมชาติ (ห้ามสีซีด จาง ขาว เทา หรือมัว) แยก PCB/ชิ้นส่วนเป็นอิสระ มีตัวหนังสือบนชิปตรงระนาบผิวและทิศทางกล้อง ตัดคำไทยถูกต้อง (IBM Plex Sans Thai / Noto Sans Thai) ห้ามใช้ `&` ในภาษาไทย ห้ามใส่ป้ายแบ่งยุค ห้ามมีป้ายเล็กๆ ด้านบนหรือเส้น Timeline แนวตั้ง
2. ประสิทธิภาพ: ล็อก 60 FPS แท้, pixelRatio(1), shadow map 1024x1024, แชร์ Geometry/Material หรือ InstancedMesh, ไม่มี SSAO/multi-pass bloom ใช้ Three.js CDN จาก https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js และตั้งค่า WebGLRenderer({ antialias: true, preserveDrawingBuffer: true })
3. เสียงและ API: มีช่อง <input id="elKey" value="" placeholder="...">, <textarea id="scriptInput">...</textarea>, และปุ่ม <button id="startBtn">...</button> ที่ยิงไป https://api.elevenlabs.io/v1/text-to-speech/... แล้วสั่งดาวน์โหลดไฟล์ .webm อัตโนมัติเมื่อจบเสียง ห้ามเด้ง alert ค้าง ไม่ใส่ BGM ปรับ SFX +30% ซิงก์จาก audioCtx.currentTime - audioStartTime
4. โครงสร้างบทพากย์: คุมความยาวบทพากย์ให้อ่านจบในประมาณ 45-60 วินาที (Hook 3 วินาทีแรก -> คืออะไร -> หน้าที่ -> บทบาท -> ความสำคัญ -> ปิดท้ายด้วย "และกดติดตาม" / "and subscribe")
"""


def notify_discord(title: str, description: str, color: int = 0x22C55E):
    webhook = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if not webhook:
        return
    try:
        requests.post(
            webhook,
            json={
                "embeds": [
                    {
                        "title": title,
                        "description": description[:4000],
                        "color": color,
                        "footer": {"text": "WORKiT Cloud Automation"},
                    }
                ]
            },
            timeout=15,
        )
    except Exception as e:
        print(f"[Discord Warning] {e}")


def pcm_to_wav_bytes(pcm_bytes: bytes, sample_rate: int = 24000) -> bytes:
    """ห่อ Raw PCM 16-bit mono จาก Gemini TTS ให้เป็นไฟล์ WAV มาตรฐาน"""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def generate_fenrir_tts(client: genai.Client, text: str, lang: str) -> tuple[bytes, str]:
    """สร้างเสียงพากย์ Fenrir (ชาย คมชัด น่าเชื่อถือ) ผ่าน Google AI Studio"""
    tts_models = ["gemini-2.5-flash-preview-tts", "gemini-2.5-pro-preview-tts"]
    for model_name in tts_models:
        for attempt in range(2):
            try:
                resp = client.models.generate_content(
                    model=model_name,
                    contents=text,
                    config=types.GenerateContentConfig(
                        response_modalities=["AUDIO"],
                        speech_config=types.SpeechConfig(
                            voice_config=types.VoiceConfig(
                                prebuilt_voice_config=types.PrebuiltVoiceConfig(
                                    voice_name="Fenrir"
                                )
                            )
                        ),
                    ),
                )
                part = resp.candidates[0].content.parts[0]
                inline = part.inline_data
                if inline and inline.data:
                    raw = inline.data
                    mime = inline.mime_type or "audio/pcm;rate=24000"
                    if "pcm" in mime or "L16" in mime:
                        rate = 24000
                        if "rate=" in mime:
                            try:
                                rate = int(mime.split("rate=")[1].split(";")[0])
                            except ValueError:
                                rate = 24000
                        return pcm_to_wav_bytes(raw, rate), "audio/wav"
                    return raw, mime
            except Exception as e:
                print(f"[Gemini TTS {model_name} Retry {attempt+1}/2] {e}")
                time.sleep(10)

    # สำรองหากโควต้า Gemini TTS เต็ม
    print(f"[TTS Fallback] Switching to gTTS ({lang})...")
    buf = io.BytesIO()
    gTTS(text=text, lang="th" if lang == "TH" else "en").write_to_fp(buf)
    return buf.getvalue(), "audio/mpeg"


def generate_topic_assets(client: genai.Client, topic: dict, langs: list[str]) -> dict:
    prompt = f"""
{MASTER_RULES}

จงสร้างเนื้อหาสำหรับเรื่องที่ {topic['id']}: {topic['title']}
ภาษาที่ต้องการ: {', '.join(langs)}

ส่งคำตอบกลับเป็น JSON เท่านั้น ตามโครงสร้างนี้:
{{
  "html_th": "โค้ด HTML สมบูรณ์ 1 ไฟล์ภาษาไทย (หรือสตริงว่างถ้าไม่ขอ TH)",
  "html_en": "โค้ด HTML สมบูรณ์ 1 ไฟล์ภาษาอังกฤษ (หรือสตริงว่างถ้าไม่ขอ EN)",
  "title_th": "ชื่อคลิปภาษาไทยสไตล์ชวนคลิกขึ้นต้นด้วย รู้มั้ยว่า... พร้อมอีโมจิ",
  "title_en": "Engaging English video title starting with Did You Know... with emoji",
  "fb_th": "คำโพสต์ Facebook ภาษาไทย: Hook คำถาม + สรุปจุดเด่น/โครงสร้างแบบเข้าใจง่าย + คำถามชวนคอมเมนต์ + ชวนกดติดตามเพจ WORKiT + Hashtags (#WORKiT ...)",
  "yt_th": "คำอธิบาย YouTube Shorts ภาษาไทย: สรุปกระชับ + ชวนคอมเมนต์ + ชวนกดติดตามช่อง WORKiT + Hashtags (#WORKiT #Shorts ...)",
  "fb_en": "Pure English Facebook post: Engaging hook + clear technical breakdown + question CTA + Follow WORKiT + Hashtags (#WORKiT ...)",
  "yt_en": "Pure English YouTube Shorts description: Concise breakdown + comment CTA + Subscribe to WORKiT + Hashtags (#WORKiT #Shorts ...)",
  "thumb_prompt": "Vertical 9:16 YouTube Shorts thumbnail, modern minimalist aesthetic, ultra-high-resolution photorealistic 8K Hybrid Modern Isometric 3D Product Render powered by Chaos V-Ray 3D Rendering and Ray Tracing with rich, vivid, true-to-life natural material colors and deep contrast (STRICTLY ZERO dull grey or uncolored polygons, ZERO washed-out highlights, NO text, NO watermarks): detailed 3D cutaway isometric diorama of {topic['title']} on a clean studio baseplate, bright white to soft pastel-blue studio gradient backdrop (#FFFFFF to #E6F0FF) with balanced studio GI and soft isometric shadows, all objects strictly inside safe margins.",
  "thumb_headline_th": "พาดหัวหน้าปกภาษาไทยสั้นคม 2-4 คำ",
  "thumb_headline_en": "SHORT ENGLISH HEADLINE 2-4 WORDS"
}}
"""
    for attempt in range(3):
        try:
            resp = client.models.generate_content(
                model="gemini-3.5-flash-lite",
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    temperature=0.4,
                ),
            )
            return json.loads(resp.text)
        except Exception as e:
            wait_sec = 25 * (attempt + 1)
            print(f"[Gemini Retry {attempt+1}/3] {e} -> wait {wait_sec}s")
            time.sleep(wait_sec)
    raise RuntimeError(f"Gemini API failed for topic #{topic['id']}")


async def render_html_video(client: genai.Client, html_code: str, lang: str, output_video: Path):
    output_video.parent.mkdir(parents=True, exist_ok=True)
    temp_html = output_video.with_suffix(".html")
    temp_html.write_text(html_code, encoding="utf-8")

    soup = BeautifulSoup(html_code, "html.parser")
    textarea = soup.find("textarea", id="scriptInput")
    if not textarea or not textarea.text.strip():
        raise ValueError(f"ไม่พบ #scriptInput ใน HTML ({lang})")

    script_text = textarea.text.strip()
    audio_bytes, audio_mime = generate_fenrir_tts(client, script_text, lang)

        async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=False,
            args=[
                "--use-gl=angle",
                "--use-angle=swiftshader",
                "--enable-unsafe-swiftshader",
                "--enable-webgl",
                "--ignore-gpu-blocklist",
                "--no-sandbox",
                "--disable-gpu-sandbox",
                "--autoplay-policy=no-user-gesture-required",
            ],
        )
        context = await browser.new_context(
            accept_downloads=True, viewport={"width": 1280, "height": 900}
        )
        page = await context.new_page()
        page.on("pageerror", lambda err: print(f"[HTML PageError] {err}"))
        page.on("console", lambda msg: print(f"[HTML Console {msg.type}] {msg.text}") if msg.type == "error" else None)

        await page.route(
            "https://api.elevenlabs.io/v1/text-to-speech/**",
            lambda route: route.fulfill(
                status=200, content_type=audio_mime, body=audio_bytes
            ),
        )
        await page.goto(temp_html.resolve().as_uri(), wait_until="networkidle")
        await page.fill("#elKey", "AI_STUDIO_FENRIR_TTS")

        async with page.expect_download(timeout=600000) as dl_info:
            await page.click("#startBtn")
        download = await dl_info.value
        await download.save_as(str(output_video))
        await browser.close()

    temp_html.unlink(missing_ok=True)


def generate_ai_studio_bg(client: genai.Client, thumb_prompt: str, bg_path: Path):
    """สร้างภาพพื้นหลัง 9:16 ผ่าน Google AI Studio (Imagen) พร้อมระบบสำรอง"""
    bg_path.parent.mkdir(parents=True, exist_ok=True)
    imagen_models = ["imagen-3.0-generate-002", "imagen-4.0-generate-001"]
    for m in imagen_models:
        try:
            res = client.models.generate_images(
                model=m,
                prompt=thumb_prompt,
                config=types.GenerateImagesConfig(
                    number_of_images=1,
                    aspect_ratio="9:16",
                    output_mime_type="image/png",
                ),
            )
            if res.generated_images:
                bg_path.write_bytes(res.generated_images[0].image.image_bytes)
                print(f"[Thumbnail] Generated via AI Studio ({m})")
                return
        except Exception as e:
            print(f"[AI Studio Imagen {m} Fallback] {e}")

    # สำรองหากบัญชี Free Tier ไม่เปิดสิทธิ์ Imagen
    encoded = urllib.parse.quote(thumb_prompt)
    img_url = f"https://image.pollinations.ai/prompt/{encoded}?width=1080&height=1920&nologo=true&model=flux"
    r = requests.get(img_url, timeout=90)
    r.raise_for_status()
    bg_path.write_bytes(r.content)


async def generate_thumbnails(
    client: genai.Client, thumb_prompt: str, headlines: dict, file_stem: str, langs: list[str]
):
    bg_path = WORK_DIR / f"{file_stem}_bg.png"
    generate_ai_studio_bg(client, thumb_prompt, bg_path)

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True, args=["--no-sandbox"])
        page = await browser.new_page(viewport={"width": 1080, "height": 1920})

        for lang in langs:
            headline = headlines.get(lang, file_stem)
            out_png = WORK_DIR / "Thumbnail" / lang / f"{file_stem}.png"
            out_png.parent.mkdir(parents=True, exist_ok=True)
            tpl_html = f"""
            <!DOCTYPE html><html><head><meta charset="utf-8">
            <link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Sans+Thai:wght@700;800&family=Plus+Jakarta+Sans:wght@800&display=swap" rel="stylesheet">
            <style>
              body {{ margin:0; width:1080px; height:1920px; position:relative; overflow:hidden;
                     background:#F8FAFC; font-family:'IBM Plex Sans Thai','Plus Jakarta Sans',sans-serif; }}
              img {{ width:100%; height:100%; object-fit:cover; }}
              .badge {{ position:absolute; top:140px; left:68px; right:68px; text-align:center;
                        background:rgba(255,255,255,0.90); backdrop-filter:blur(12px);
                        border:2px solid rgba(15,23,42,0.14); padding:34px 40px; border-radius:30px;
                        box-shadow:0 24px 54px rgba(15,23,42,0.18); }}
              .title {{ font-size:76px; font-weight:800; color:#0F172A; line-height:1.18;
                        text-shadow:0 0 14px rgba(255,255,255,0.95), 0 4px 12px rgba(15,23,42,0.14); }}
            </style></head><body>
              <img src="{bg_path.resolve().as_uri()}" />
              <div class="badge">
                <div class="title">{headline}</div>
              </div>
            </body></html>
            """
            tpl_path = WORK_DIR / f"tpl_{lang}.html"
            tpl_path.write_text(tpl_html, encoding="utf-8")
            await page.goto(tpl_path.resolve().as_uri(), wait_until="networkidle")
            await page.screenshot(path=str(out_png), type="png")
            tpl_path.unlink(missing_ok=True)

        await browser.close()
    bg_path.unlink(missing_ok=True)


def upload_to_gdrive():
    subprocess.run(
        ["rclone", "copy", str(WORK_DIR), "gdrive:WORKiT_Auto", "--transfers", "4"],
        check=True,
    )


async def main():
    api_key = os.environ["GEMINI_API_KEY"]
    client = genai.Client(api_key=api_key)

    langs = [x.strip().upper() for x in os.environ.get("LANGUAGES", "TH,EN").split(",") if x.strip()]
    max_items = int(os.environ.get("MAX_ITEMS", "10"))
    raw_ids = os.environ.get("TOPIC_IDS", "").strip()
    target_ids = {int(x.strip()) for x in raw_ids.split(",") if x.strip().isdigit()} if raw_ids else set()

    topics = json.loads(TOPICS_FILE.read_text(encoding="utf-8"))
    selected = []
    for t in topics:
        if target_ids:
            if t["id"] in target_ids:
                selected.append(t)
        elif t.get("status") != "done" and len(selected) < max_items:
            selected.append(t)

    if not selected:
        notify_discord("ℹ️ WORKiT: ไม่มีคิวงานใหม่", "ทุกเรื่องใน `topics.json` ทำเสร็จเรียบร้อยแล้วครับ", 0x3B82F6)
        return

    notify_discord(
        "🚀 เริ่มสร้างคลิป WORKiT อัตโนมัติ (AI Studio: Fenrir)",
        f"**จำนวน:** {len(selected)} เรื่อง\n**ภาษา:** {', '.join(langs)}\n**รายการ:** "
        + ", ".join(f"#{t['id']} {t['slug']}" for t in selected),
        0x3B82F6,
    )

    completed_logs, error_logs = [], []

    for idx, topic in enumerate(selected):
        file_stem = f"{topic['id']}_{topic['slug']}"
        print(f"=== [{idx+1}/{len(selected)}] Processing #{file_stem} ===")
        try:
            assets = generate_topic_assets(client, topic, langs)

            meta_file = WORK_DIR / "Metadata" / f"{file_stem}.txt"
            meta_file.parent.mkdir(parents=True, exist_ok=True)
            meta_text = (
                f"=== ชื่อคลิป (Titles) ===\n"
                f"TH: {assets.get('title_th', '')}\n"
                f"EN: {assets.get('title_en', '')}\n\n"
                f"=== 1. Facebook ไทย ===\n{assets.get('fb_th', '')}\n\n"
                f"=== 2. YouTube ไทย ===\n{assets.get('yt_th', '')}\n\n"
                f"=== 3. Facebook อังกฤษ ===\n{assets.get('fb_en', '')}\n\n"
                f"=== 4. YouTube อังกฤษ ===\n{assets.get('yt_en', '')}\n"
            )
            meta_file.write_text(meta_text, encoding="utf-8")

            for lang in langs:
                html_code = assets.get(f"html_{lang.lower()}", "")
                if not html_code:
                    raise ValueError(f"Gemini ไม่ได้ส่งโค้ด HTML ({lang})")
                out_vid = WORK_DIR / "Video" / lang / f"{file_stem}.webm"
                await render_html_video(client, html_code, lang, out_vid)
                if lang not in topic["done_langs"]:
                    topic["done_langs"].append(lang)

            await generate_thumbnails(
                client,
                assets.get("thumb_prompt", topic["title"]),
                {
                    "TH": assets.get("thumb_headline_th", topic["title"]),
                    "EN": assets.get("thumb_headline_en", topic["slug"]),
                },
                file_stem,
                langs,
            )

            upload_to_gdrive()

            topic["status"] = "done" if set(["TH", "EN"]).issubset(set(topic["done_langs"])) else "partial"
            completed_logs.append(f"✅ **#{file_stem}** ({', '.join(langs)})")

        except Exception as e:
            topic["status"] = "error"
            error_logs.append(f"❌ **#{file_stem}**: `{e}`")
            print(f"[Error #{file_stem}] {e}")

        TOPICS_FILE.write_text(json.dumps(topics, ensure_ascii=False, indent=2), encoding="utf-8")
        if idx < len(selected) - 1:
            time.sleep(20)

    drive_url = os.environ.get("GDRIVE_FOLDER_URL", "")
    summary = "\n".join(completed_logs + error_logs)
    if drive_url:
        summary += f"\n\n📂 **เปิด Google Drive:** {drive_url}"

    notify_discord(
        "🎬 WORKiT เรนเดอร์เสร็จสิ้น!",
        summary,
        0x22C55E if not error_logs else 0xF59E0B,
    )


if __name__ == "__main__":
    asyncio.run(main())
