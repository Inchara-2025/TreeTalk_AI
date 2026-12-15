"""Render a short, factual tree-to-guardian thank-you MP4 using local FFmpeg."""
from pathlib import Path
from PIL import Image, ImageFont, ImageOps
import math, re, shutil, subprocess, tempfile


def _ffmpeg() -> str:
    """FFmpeg from PATH if installed, otherwise the copy bundled by the imageio-ffmpeg package."""
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        raise RuntimeError("FFmpeg is not available. Run: python -m pip install -r requirements.txt")


def _media_seconds(path) -> float:
    """Duration of a media file, read from ffmpeg's own output (no separate ffprobe needed)."""
    r = subprocess.run([_ffmpeg(), "-hide_banner", "-i", str(path)], capture_output=True, text=True)
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr or "")
    if not m:
        raise ValueError("duration not found")
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))

LANGS = {"en":"English", "kn":"Kannada", "hi":"Hindi", "ta":"Tamil", "te":"Telugu", "ml":"Malayalam", "mr":"Marathi", "bn":"Bengali"}
VOICE_MAP = {
    "en": {"friendly":"en-US-JennyNeural", "cheerful":"en-US-AnaNeural", "wise":"en-US-GuyNeural", "playful":"en-US-AriaNeural"},
    "kn": {"friendly":"kn-IN-SapnaNeural", "cheerful":"kn-IN-SapnaNeural", "wise":"kn-IN-GaganNeural", "playful":"kn-IN-GaganNeural"},
    "hi": {"friendly":"hi-IN-SwaraNeural", "cheerful":"hi-IN-SwaraNeural", "wise":"hi-IN-MadhurNeural", "playful":"hi-IN-MadhurNeural"},
    "ta": {"friendly":"ta-IN-PallaviNeural", "cheerful":"ta-IN-PallaviNeural", "wise":"ta-IN-ValluvarNeural", "playful":"ta-IN-ValluvarNeural"},
    "te": {"friendly":"te-IN-ShrutiNeural", "cheerful":"te-IN-ShrutiNeural", "wise":"te-IN-MohanNeural", "playful":"te-IN-MohanNeural"},
    "ml": {"friendly":"ml-IN-SobhanaNeural", "cheerful":"ml-IN-SobhanaNeural", "wise":"ml-IN-MidhunNeural", "playful":"ml-IN-MidhunNeural"},
    "mr": {"friendly":"mr-IN-AarohiNeural", "cheerful":"mr-IN-AarohiNeural", "wise":"mr-IN-ManoharNeural", "playful":"mr-IN-ManoharNeural"},
    "bn": {"friendly":"bn-IN-TanishaaNeural", "cheerful":"bn-IN-TanishaaNeural", "wise":"bn-IN-BashkarNeural", "playful":"bn-IN-BashkarNeural"},
}
# All visible fixed captions are localized; dynamic names/dates remain factual source data.
VIDEO_LABELS = {
    "en": {"message": "A MESSAGE FROM YOUR TREE", "memories": "OUR ADOPTION MEMORIES", "thanks": "THANK YOU, GUARDIAN!", "hello": "Hello", "memory": "A memory from our tree adoption", "footer": "TreeTalk AI"},
    "kn": {"message": "ನಿಮ್ಮ ಮರದಿಂದ ಒಂದು ಸಂದೇಶ", "memories": "ನಮ್ಮ ದತ್ತು ಸ್ವೀಕಾರದ ನೆನಪುಗಳು", "thanks": "ಧನ್ಯವಾದಗಳು, ಪೋಷಕರೇ!", "hello": "ನಮಸ್ಕಾರ", "memory": "ನಮ್ಮ ಮರದ ದತ್ತು ಸ್ವೀಕಾರದ ಒಂದು ನೆನಪು", "footer": "ಟ್ರೀಟಾಕ್ AI"},
    "hi": {"message": "आपके पेड़ का एक संदेश", "memories": "हमारी गोद लेने की यादें", "thanks": "धन्यवाद, संरक्षक!", "hello": "नमस्ते", "memory": "हमारे पेड़ को अपनाने की एक याद", "footer": "ट्रीटॉक AI"},
    "ta": {"message": "உங்கள் மரத்திடமிருந்து ஒரு செய்தி", "memories": "நமது மரம் தத்தெடுத்த நினைவுகள்", "thanks": "நன்றி, பாதுகாவலரே!", "hello": "வணக்கம்", "memory": "நமது மரத் தத்தெடுப்பின் ஒரு நினைவு", "footer": "ட்ரீடாக் AI"},
    "te": {"message": "మీ చెట్టు నుండి ఒక సందేశం", "memories": "మన చెట్టు దత్తత జ్ఞాపకాలు", "thanks": "ధన్యవాదాలు, సంరక్షకులారా!", "hello": "నమస్కారం", "memory": "మన చెట్టు దత్తతలోని ఒక జ్ఞాపకం", "footer": "ట్రీటాక్ AI"},
    "ml": {"message": "നിങ്ങളുടെ മരത്തിൽ നിന്നൊരു സന്ദേശം", "memories": "നമ്മുടെ വൃക്ഷദത്തെടുക്കൽ ഓർമ്മകൾ", "thanks": "നന്ദി, സംരക്ഷകരേ!", "hello": "നമസ്കാരം", "memory": "നമ്മുടെ വൃക്ഷദത്തെടുക്കലിലെ ഒരു ഓർമ്മ", "footer": "ട്രീടോക്ക് AI"},
    "mr": {"message": "तुमच्या झाडाकडून एक संदेश", "memories": "आपल्या वृक्षदत्तक आठवणी", "thanks": "धन्यवाद, वृक्षपालक!", "hello": "नमस्कार", "memory": "आपल्या वृक्षदत्तक प्रवासाची आठवण", "footer": "ट्रीटॉक AI"},
    "bn": {"message": "আপনার গাছের পক্ষ থেকে একটি বার্তা", "memories": "আমাদের গাছ দত্তক নেওয়ার স্মৃতি", "thanks": "ধন্যবাদ, অভিভাবক!", "hello": "নমস্কার", "memory": "আমাদের গাছ দত্তক নেওয়ার একটি স্মৃতি", "footer": "ট্রিটক AI"},
}

PERSONALITIES = {
    "friendly": ("Friendly", "Hello {name}! I am {tree}. Thank you for being my guardian. {care} I hope you continue caring for trees."),
    "cheerful": ("Cheerful", "Hi {name}! Your {tree} here! I am happy to share this little memory. {care} Thank you for helping nature!"),
    "wise": ("Wise", "Greetings {name}. I am {tree}. Every act of care matters. {care} Thank you for supporting the green world."),
    "playful": ("Playful", "Hey {name}! It is your {tree} talking. {care} Keep spreading green happiness. Thank you, guardian!")
}

def _font(size, bold=False):
    # Nirmala UI is bundled with Windows and supports Kannada and other Indic scripts.
    candidates = [
        r"C:\Windows\Fonts\NirmalaB.ttf" if bold else r"C:\Windows\Fonts\Nirmala.ttf",
        r"C:\Windows\Fonts\NirmalaUI-Bold.ttf" if bold else r"C:\Windows\Fonts\Nirmala.ttf",
        r"C:\Windows\Fonts\NirmalaS.ttf",
        "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for f in candidates:
        try: return ImageFont.truetype(f, size)
        except Exception: pass
    return ImageFont.load_default()

def _fit_photo(path, size):
    try:
        im = Image.open(path).convert("RGB")
        return ImageOps.fit(im, size)
    except Exception: return None

def render_tree_video(*, output: Path, tree_name: str, guardian_names: list[str], start_date: str,
                      end_date: str, duration: str, care_lines: list[str], photo_paths: list[Path],
                      language: str="en", personality: str="friendly", translated_script: str | None = None,
                       benefits_text: str | None = None) -> dict:
    """Render one MP4 (as long as the narration) using the adopted tree's real photograph throughout."""
    if language not in LANGS: raise ValueError("Unsupported narration language")
    if personality not in PERSONALITIES: raise ValueError("Unsupported tree personality")

    # The first supplied image is the registered/adopted tree photo. Never substitute artwork.
    existing_photos = [Path(p) for p in photo_paths if p and Path(p).is_file()]
    if not existing_photos:
        raise ValueError("The adopted tree photograph is missing. Upload a tree photo before generating the video.")
    tree_photo = _fit_photo(existing_photos[0], (720, 1280))
    if tree_photo is None:
        raise ValueError("The adopted tree photograph could not be opened. Please upload it again.")

    names = ", ".join(guardian_names) if guardian_names else "TreeTalk AI guardians"
    # Build a fuller narration from adoption facts so the voice does not finish
    # after a few seconds while the photograph continues silently.
    if language != "en" and not translated_script:
        raise ValueError("A translated narration script is required for this language.")
    if translated_script:
        script = translated_script
    else:
        verified_summary = (
            "The care activities recorded and verified for my journey are: " +
            "; ".join(care_lines[:6]) + "."
            if care_lines else
            "There were no verified care activities recorded for this adoption, and I will not make up any."
        )
        opening = {
            "friendly": f"Hello {names}. I am {tree_name}, and this is my adoption story.",
            "cheerful": f"Hi {names}. Your tree {tree_name} is sharing a little story with you.",
            "wise": f"Greetings {names}. I am {tree_name}. Every act of care deserves to be remembered.",
            "playful": f"Hey {names}. It is me, {tree_name}, sharing my tree adoption journey."
        }[personality]
        intro = (f" I am a {tree_name}. {benefits_text}" if benefits_text else
                 f" I am {tree_name}, and trees like me provide shade and support local nature.")
        script = (opening + intro + " My guardians on this adoption journey were " + names + ". "
                  "My adoption journey began on " + start_date +
                  " and reached its completion on " + end_date +
                  ". The adoption period was " + duration +
                  ". " + verified_summary +
                  " Thank you for being part of this journey and for choosing to care for a tree. "
                  "Your time and attention make this adoption meaningful. "
                  "I hope this experience inspires you to continue protecting trees and nature. "
                  "With gratitude, your tree, " + tree_name + ".")

    # Photo-only video: keep the real adopted-tree photograph on screen for the
    # entire clip. No illustration, captions, cards, or separate end slate.
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="treetalk_video_") as td:
        td = Path(td)
        W, H, FPS = 720, 1280, 10

        # 1) Narration first, so the picture is exactly as long as the speech
        #    (a fixed length used to cut long, translated narrations off mid-sentence).
        audio = td / "narration.mp3"
        audio_ok = False
        try:
            # Personality changes both the selected language voice (where the
            # provider offers alternatives) and the delivery rate/pitch.
            # Small adjustments keep speech natural while making each choice audible.
            delivery = {
                "friendly": {"rate": "+0%", "pitch": "+0Hz", "tempo": 1.00, "pitch_factor": 1.00},
                "cheerful": {"rate": "+10%", "pitch": "+12Hz", "tempo": 1.08, "pitch_factor": 1.04},
                "wise": {"rate": "-12%", "pitch": "-4Hz", "tempo": 0.92, "pitch_factor": 0.97},
                "playful": {"rate": "+7%", "pitch": "+7Hz", "tempo": 1.05, "pitch_factor": 1.03},
            }[personality]
            edge_ok = False
            try:
                import asyncio, edge_tts
                voice = VOICE_MAP[language][personality]

                async def make_voice():
                    await edge_tts.Communicate(
                        script, voice, rate=delivery["rate"], pitch=delivery["pitch"]
                    ).save(str(audio))
                asyncio.run(make_voice())
                edge_ok = audio.is_file() and audio.stat().st_size > 0
            except Exception:
                edge_ok = False

            if not edge_ok:
                # gTTS still honours the selected language. Apply a subtle audio
                # tempo/pitch treatment so personality remains distinguishable.
                from gtts import gTTS
                gTTS(script, lang=language).save(str(audio))
                if audio.is_file() and audio.stat().st_size > 0 and personality != "friendly":
                    styled = td / "narration_styled.mp3"
                    factor = delivery["pitch_factor"]
                    tempo = delivery["tempo"]
                    audio_filter = f"atempo={tempo:.3f},asetrate=44100*{factor:.3f},aresample=44100"
                    subprocess.run([_ffmpeg(), "-y", "-loglevel", "error", "-i", str(audio),
                                    "-filter:a", audio_filter, "-q:a", "3", str(styled)],
                                   check=True, capture_output=True)
                    styled.replace(audio)
            audio_ok = audio.is_file() and audio.stat().st_size > 0
        except Exception:
            audio_ok = False   # keep a photo-only MP4 if voice generation is unavailable

        seconds = 12.0
        if audio_ok:
            try:
                seconds = min(300.0, max(5.0, _media_seconds(audio) + 1.0))
            except Exception:
                seconds = 60.0

        # 2) A subtle continuous zoom keeps the real photograph natural and visible.
        frames = td / "frames"
        frames.mkdir()
        total_frames = max(1, math.ceil(seconds * FPS))
        for frame_no in range(total_frames):
            zoom = 1.0 + 0.018 * (frame_no / max(1, total_frames - 1))
            zw, zh = int(W * zoom), int(H * zoom)
            frame = ImageOps.fit(tree_photo.resize((zw, zh)), (W, H))
            frame.save(frames / f"{frame_no:04d}.jpg", quality=92)

        silent = td / "silent.mp4"
        subprocess.run([_ffmpeg(), "-y", "-loglevel", "error", "-framerate", str(FPS),
                        "-i", str(frames / "%04d.jpg"), "-c:v", "libx264",
                        "-pix_fmt", "yuv420p", "-r", str(FPS), str(silent)],
                       check=True, capture_output=True)

        # 3) Mux. The tail is only the 1 s margin added above; -shortest ends with the audio.
        if audio_ok:
            subprocess.run([_ffmpeg(), "-y", "-loglevel", "error", "-i", str(silent),
                            "-i", str(audio), "-c:v", "copy", "-c:a", "aac",
                            "-shortest", "-movflags", "+faststart", str(output)],
                           check=True, capture_output=True)
        else:
            subprocess.run([_ffmpeg(), "-y", "-loglevel", "error", "-i", str(silent),
                            "-c", "copy", "-movflags", "+faststart", str(output)],
                           check=True, capture_output=True)
    # Report the real rendered duration rather than the former fixed 30 seconds.
    try:
        duration_seconds = round(_media_seconds(output), 2)
    except Exception:
        duration_seconds = 0.0
    return {"video_path": str(output), "duration_seconds": duration_seconds,
            "narration_available": audio_ok, "language": LANGS[language],
            "personality": PERSONALITIES[personality][0], "script": script}
