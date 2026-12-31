import asyncio
import json
import os
import subprocess
import time
import urllib.parse
from pathlib import Path

import edge_tts
from gtts import gTTS
import requests
from bs4 import BeautifulSoup
from google import genai
from google.genai import types
from playwright.async_api import async_playwright

ROOT_DIR = Path(__file__).resolve().parent.parent
TOPICS_FILE = ROOT_DIR / "topics.json"
WORK_DIR = ROOT_DIR / "build_output"

VOICE_MAP = {
    "TH": "th-TH-NiwatNeural",
    "EN": "en-US-AndrewNeural",
}

MASTER_RULES = """
ต่อจากโปรเจกต์เดิมของช่อง WORKiT (ซีรีส์ Motion Infographic แนวตั้ง 9:16 • 1080x1920 • 60 FPS) โดยยึดตามกติกาเหล่านี้ทุกครั้ง:
1. ภาพและสี: 8K Chaos V-Ray Isometric 3D + Zero-Flicker Hardware Z-Buffer บนฉากสว่างสะอาดตา (#FFFFFF / #F8FAFC ถึง #E8F1FC) ตัวอักษร #0F172A กฎเหล็กสีวัตถุจริงตามธรรมชาติ (ห้ามสีซีด จาง ขาว หรือมัว) แยก PCB/ชิ้นส่วนเป็นอิสระ มีตัวหนังสือบนชิปตรงระนาบผิวและทิศทางกล้อง ตัดคำไทยถูกต้อง (IBM Plex Sans Thai / Noto Sans Thai) ห้ามใช้ `&` ในภาษาไทย ห้ามใส่ป้ายแบ่งยุค ห้ามมีป้ายเล็กๆ ด้านบนหรือเส้น Timeline แนวตั้ง
2. ประสิทธิภาพ: ล็อก 60 FPS แท้, pixelRatio(1), shadow map 1024x1024, แชร์ Geometry/Material หรือ InstancedMesh, ไม่มี SSAO/multi-pass bloom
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


def generate_topic_assets(client: genai.Client, topic: dict, langs: list[str]) -> dict:
    prompt = f"""
{MASTER_RULES}

จงสร้างเนื้อหาสำหรับเรื่องที่ {topic['id']}: {topic['title']}
ภาษาที่ต้องการ: {', '.join(langs)}

ส่งคำตอบกลับเป็น JSON เท่านั้น ตามโครงสร้างนี้:
{{
  "html_th": "โค้ด HTML สมบูรณ์ 1 ไฟล์ภาษาไทย (หรือสตริงว่างถ้าไม่ขอ TH)",
  "html_en": "โค้ด HTML สมบูรณ์ 1 ไฟล์ภาษาอังกฤษ (หรือสตริงว่างถ้าไม่ขอ EN)",
  "metadata_th": "ชื่อคลิป / คำอธิบาย / Hashtags ภาษาไทย (ไม่เกิน 150 ตัวอักษร)",
  "metadata_en": "Video Title / Description / Hashtags in English (max 150 chars)",
  "thumb_prompt": "English 3D V-Ray isometric product render prompt for clean light background, no text, vertical 9:16",
  "thumb_headline_th": "พาดหัวหน้าปกภาษาไทยสั้นๆ 3-5 คำ",
  "thumb_headline_en": "Short English thumbnail headline 2-4 words"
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


async def render_html_video(html_code: str, lang: str, output_video: Path):
    output_video.parent.mkdir(parents=True, exist_ok=True)
    temp_html = output_video.with_suffix(".html")
    temp_mp3 = output_video.with_suffix(".mp3")
    temp_html.write_text(html_code, encoding="utf-8")

    soup = BeautifulSoup(html_code, "html.parser")
    textarea = soup.find("textarea", id="scriptInput")
    if not textarea or not textarea.text.strip():
        raise ValueError(f"ไม่พบ #scriptInput ใน HTML ({lang})")

    script_text = textarea.text.strip()
    tts_ok = False
for attempt in range(2):
    try:
        await edge_tts.Communicate(script_text, VOICE_MAP[lang], rate="+5%").save(str(temp_mp3))
        if temp_mp3.exists() and temp_mp3.stat().st_size > 1000:
            tts_ok = True
            break
    except Exception as e:
        print(f"[Edge-TTS Retry {attempt+1}/2] {e}")
        await asyncio.sleep(5)
if not tts_ok:
    print(f"[TTS Fallback] Switching to gTTS ({lang})...")
    gTTS(text=script_text, lang="th" if lang == "TH" else "en").save(str(temp_mp3))
    mp3_bytes = temp_mp3.read_bytes()

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=True,
            args=[
                "--use-gl=angle",
                "--use-angle=swiftshader",
                "--enable-webgl",
                "--ignore-gpu-blocklist",
                "--no-sandbox",
                "--autoplay-policy=no-user-gesture-required",
            ],
        )
        context = await browser.new_context(accept_downloads=True, viewport={"width": 1280, "height": 900})
        page = await context.new_page()

        await page.route(
            "https://api.elevenlabs.io/v1/text-to-speech/**",
            lambda route: route.fulfill(status=200, content_type="audio/mpeg", body=mp3_bytes),
        )
        await page.goto(temp_html.resolve().as_uri(), wait_until="networkidle")
        await page.fill("#elKey", "FREE_EDGE_TTS")

        async with page.expect_download(timeout=600000) as dl_info:
            await page.click("#startBtn")
        download = await dl_info.value
        await download.save_as(str(output_video))
        await browser.close()

    temp_html.unlink(missing_ok=True)
    temp_mp3.unlink(missing_ok=True)


async def generate_thumbnails(thumb_prompt: str, headlines: dict, file_stem: str, langs: list[str]):
    encoded = urllib.parse.quote(f"{thumb_prompt}, clean white studio background, no text, 8k isometric 3d render")
    img_url = f"https://image.pollinations.ai/prompt/{encoded}?width=1080&height=1920&nologo=true&model=flux"
    bg_path = WORK_DIR / f"{file_stem}_bg.jpg"
    bg_path.parent.mkdir(parents=True, exist_ok=True)

    r = requests.get(img_url, timeout=90)
    r.raise_for_status()
    bg_path.write_bytes(r.content)

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True, args=["--no-sandbox"])
        page = await browser.new_page(viewport={"width": 1080, "height": 1920})

        for lang in langs:
            headline = headlines.get(lang, file_stem)
            out_png = WORK_DIR / "Thumbnail" / lang / f"{file_stem}.png"
            out_png.parent.mkdir(parents=True, exist_ok=True)
            tpl_html = f"""
            <!DOCTYPE html><html><head><meta charset="utf-8">
            <link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Sans+Thai:wght@700;800&display=swap" rel="stylesheet">
            <style>
              body {{ margin:0; width:1080px; height:1920px; position:relative; overflow:hidden;
                     background:#F8FAFC; font-family:'IBM Plex Sans Thai',sans-serif; }}
              img {{ width:100%; height:100%; object-fit:cover; }}
              .overlay {{ position:absolute; top:110px; left:60px; right:60px; text-align:center;
                          background:rgba(255,255,255,0.92); padding:36px 40px; border-radius:32px;
                          box-shadow:0 20px 50px rgba(15,23,42,0.18); }}
              .brand {{ font-size:38px; font-weight:800; color:#2563EB; letter-spacing:2px; margin-bottom:10px; }}
              .title {{ font-size:74px; font-weight:800; color:#0F172A; line-height:1.2; }}
            </style></head><body>
              <img src="{bg_path.resolve().as_uri()}" />
              <div class="overlay">
                <div class="brand">WORKiT</div>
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
        "🚀 เริ่มสร้างคลิป WORKiT อัตโนมัติ",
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

            # บันทึก Metadata
            meta_file = WORK_DIR / "Metadata" / f"{file_stem}.txt"
            meta_file.parent.mkdir(parents=True, exist_ok=True)
            meta_file.write_text(
                f"=== TH ===\n{assets.get('metadata_th', '')}\n\n=== EN ===\n{assets.get('metadata_en', '')}\n",
                encoding="utf-8",
            )

            # เรนเดอร์วิดีโอแต่ละภาษา
            for lang in langs:
                html_code = assets.get(f"html_{lang.lower()}", "")
                if not html_code:
                    raise ValueError(f"Gemini ไม่ได้ส่งโค้ด HTML ({lang})")
                out_vid = WORK_DIR / "Video" / lang / f"{file_stem}.webm"
                await render_html_video(html_code, lang, out_vid)
                if lang not in topic["done_langs"]:
                    topic["done_langs"].append(lang)

            # เจนหน้าปก 9:16 แยกภาษา
            await generate_thumbnails(
                assets.get("thumb_prompt", topic["title"]),
                {"TH": assets.get("thumb_headline_th", topic["title"]), "EN": assets.get("thumb_headline_en", topic["slug"])},
                file_stem,
                langs,
            )

            # อัปโหลดขึ้น Google Drive ทันทีหลังจบแต่ละเรื่อง
            upload_to_gdrive()

            topic["status"] = "done" if set(["TH", "EN"]).issubset(set(topic["done_langs"])) else "partial"
            completed_logs.append(f"✅ **#{file_stem}** ({', '.join(langs)})")

        except Exception as e:
            topic["status"] = "error"
            error_logs.append(f"❌ **#{file_stem}**: `{e}`")
            print(f"[Error #{file_stem}] {e}")

        # เซฟสถานะลง topics.json ทุกรอบ และเว้นช่วงกัน Gemini Rate Limit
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
