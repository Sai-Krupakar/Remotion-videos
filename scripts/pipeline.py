"""Fully automatic stickman video: topic -> AI script -> narration -> render -> YouTube upload.

  python scripts/pipeline.py                      # pick a topic, make the video, upload it
  python scripts/pipeline.py --topic "Why bees matter"
  python scripts/pipeline.py --length long        # ~4-5 min landscape video instead of a Short
  python scripts/pipeline.py --length 8           # custom length: an ~8 minute landscape video
  python scripts/pipeline.py --no-upload          # make the video only
  python scripts/pipeline.py --auth-only          # one-time YouTube login
  python scripts/pipeline.py --script-file my-script.json --no-upload   # skip the AI step

Topics come from --topic, else the first line of topics.txt (removed once uploaded), else the
AI invents one (and re-invents it if the idea itself looks like a repeat, before writing a full
script). Either way, a topic or title too similar to something in outputs/auto/history.json is
rejected (use --force to make it anyway). Settings live in .env (see .env.example). Everything
is written to outputs/auto/<date>-<slug>/.
"""

from __future__ import annotations

import argparse
import datetime as dt
import difflib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

AUTO_DIR = ROOT / "outputs" / "auto"
HISTORY = AUTO_DIR / "history.json"
TOPICS = ROOT / "topics.txt"
SECRETS = ROOT / ".secrets"
EXAMPLE_SCRIPT = ROOT / "src" / "stories" / "little-seed-script.json"
MAX_ATTEMPTS = 4
SHORTS_MAX_MINUTES = 1.6  # above this, the video is landscape/regular instead of a portrait Short
SECONDS_PER_LINE = 3.0  # rough average once narration + pause overhead is included; calibrates scene/line targets

ACTIONS = ["idle", "walking", "running", "jumping", "falling", "sitting", "standing-up", "waving", "talking",
           "thinking", "pointing", "celebrating", "looking-around", "shaking-head", "surprised", "sleeping", "stretching"]
EXPRESSIONS = ["neutral", "happy", "sad", "angry", "surprised", "confused", "crying", "laughing", "scared", "thinking"]


def estimate_lines(minutes: float) -> int:
    return max(8, round(minutes * 60 / SECONDS_PER_LINE))


def min_lines_for(minutes: float) -> int:
    """A floor well below the target, so a weaker model's attempt isn't rejected for being merely less generous."""
    return max(6, round(estimate_lines(minutes) * 0.6))


def build_system_prompt(minutes: float) -> str:
    lines = estimate_lines(minutes)
    lines_low, lines_high = max(6, round(lines * 0.85)), round(lines * 1.2)
    scenes_low, scenes_high = max(3, round(lines_low / 2.3)), round(lines_high / 2.1)
    is_short = minutes <= SHORTS_MAX_MINUTES
    video_kind = f"a YouTube Shorts video (portrait, about {minutes:.1f} minutes long)" if is_short \
        else f"a regular YouTube video (landscape, about {minutes:.1f} minutes long)"
    scene_rule = (f'- "scenes": {scenes_low}-{scenes_high} scenes, each {{"id": "kebab-case", "place": '
                  f'"<place name>", "lines": [2-3 lines]}}.\n  {lines_low}-{lines_high} lines in total, aiming '
                  f"for a video of about {minutes:.1f} minutes.")
    example_note = "the example below exactly" if lines_high <= 30 else \
        f"the structure, pacing and continuity rules of the example below, scaled up to about {lines_high} lines"
    return f"""You write animated explainer stories for a YouTube channel. You are writing {video_kind}. The video
is drawn automatically from a JSON script: a cartoon stickman hero, simple backgrounds, props, camera moves,
captions and narration. Reply with ONE JSON object only:
{{"youtube": {{"title": str (max 90 chars, catchy, no emojis), "description": str (2-4 sentences, then 3-5 hashtags),
  "tags": [5-12 short strings]}},
 "script": <story script>}}

STORY SCRIPT FORMAT (follow {example_note}; any other field is an error):
- "title", "hero": {{"characterType": "toon", "scale": 1.75}}, "places", "scenes". Do not set "voice".
- "places": every real spot is defined once: {{"<name>": {{"location": L, "props": [fixtures]}}}}.
  L is one of: sidewalk, garden, living-room, park, street, room, bedroom, night.
{scene_rule} Each line is ONE narrated sentence of 6-14 words, past tense, third person.
- Line fields: "text" (required), "move" (stay | walk | run | enter-left | enter-right | exit-left | exit-right),
  "to" (hero x target 0.15-0.85), "action" ({", ".join(ACTIONS)}),
  "expression" ({", ".join(EXPRESSIONS)}), "camera" (wide | push-in | pull-out | close-up | punch-in | follow | prop),
  "props", "cast", "tag" (1-4 word label, on about a third of lines), "highlight" (1-2 words copied from the text),
  "letterbox" (true for dramatic or sad moments), "take" (ids of kept props the hero picks up).
- Screen coordinates: x 0 = left, 1 = right. Characters stand on the ground automatically.
  Prop "y" (ground level ~0.75-0.8): seed 0.79 scale 0.35, sprout 0.75 scale 0.8, flower 0.76 scale 0.7-1.2,
  garden-bed 0.8 scale 1.1, bench 0.775 scale 0.7, tree 0.7 scale 1, lamp-post 0.62 scale 0.9, car 0.86 scale 0.9,
  house 0.62 scale 1, plant-pot 0.7 scale 0.75, sofa 0.71 scale 1.05, table 0.73 scale 0.6, laptop 0.665 scale 0.4
  (on a table), chair 0.74 scale 0.8, bed 0.77 scale 1.3, door 0.6 scale 0.8, clock 0.35 scale 0.8,
  phone 0.6 scale 0.4, box 0.6 scale 0.32 (with "carry": true the hero holds it), watering-can 0.65 scale 0.55,
  bee 0.5-0.6 scale 0.45, alarm 0.6 scale 0.8, obstacle 0.86 scale 1.
  Prop fields: id, keep, type, x, y, scale, rotation, appear (pop-in second, 0.2-1.8), from [x, y] + at (fly in,
  at 0.8-2.0), carry.
- CONTINUITY: anything that should stay in a place (planted things, built things, furniture added later) uses
  "keep": true with an "id"; it then appears automatically in every later shot of that place, so do not repeat it.
  Reuse the same id to change it (sprout -> flower). A kept prop can never be used in another place unless a line
  first lists its id in "take". Keep the same place for the same real-world spot for the whole story.
- "cast": other characters in this shot only: {{"id", "x", "enter": "left"|"right" (optional), "action",
  "expression", "accessory": "cap"|"bow"}}. List them again in every line where they are present, with the same
  id and accessory. Keep characters at least 0.3 apart in x and away from props they would hide.
- Camera "prop" focuses the last prop listed in the line; use it only for lines that list props. Vary cameras; a
  hard "punch-in" works for surprises, "close-up" for feelings, "pull-out" to reveal places.
- Content: original, upbeat, family-friendly for a general audience, accurate when explaining facts, no real people,
  brands or copyrighted characters. Strong hook in the first line and a satisfying ending or takeaway.

EXAMPLE SCRIPT ({example_note}):
{EXAMPLE_SCRIPT.read_text(encoding="utf-8-sig")}
"""


def load_env() -> None:
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for raw in env_file.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def http_session():
    try:
        import truststore  # uses the Windows certificate store (needed behind corporate proxies)

        truststore.inject_into_ssl()
    except ImportError:
        pass
    import requests

    return requests.Session()


# ---------------------------------------------------------------- AI script writing

def ask_llm(messages: list[dict], system_prompt: str) -> str:
    """messages: [{"role": "user"|"assistant", "text": str}]. Returns the model's text reply."""
    import requests

    session = http_session()
    provider = os.environ.get("LLM_PROVIDER", "gemini").lower()
    for attempt in range(5):
        try:
            if provider == "gemini":
                key = os.environ.get("GEMINI_API_KEY") or sys.exit("Set GEMINI_API_KEY in .env (see .env.example).")
                model = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
                response = session.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                    headers={"x-goog-api-key": key},
                    json={
                        "systemInstruction": {"parts": [{"text": system_prompt}]},
                        "contents": [
                            {"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["text"]}]}
                            for m in messages
                        ],
                        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.9},
                    },
                    timeout=300,
                )
            else:
                key = os.environ.get("OPENAI_API_KEY") or sys.exit("Set OPENAI_API_KEY in .env.")
                base = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
                response = session.post(
                    f"{base}/chat/completions",
                    headers={"Authorization": f"Bearer {key}"},
                    json={
                        "model": os.environ.get("OPENAI_MODEL", "gpt-4o-mini"),
                        "response_format": {"type": "json_object"},
                        "messages": [{"role": "system", "content": system_prompt}]
                        + [{"role": m["role"], "content": m["text"]} for m in messages],
                    },
                    timeout=300,
                )
        except requests.exceptions.RequestException as error:
            # Dropped connections, timeouts etc. raise before there is any response to check a status code on.
            if attempt < 4:
                wait = 20 * (attempt + 1)
                print(f"  AI connection problem ({error.__class__.__name__}); retrying in {wait}s")
                time.sleep(wait)
                continue
            sys.exit(f"AI request kept failing to connect: {error}")
        if response.status_code in (429, 500, 502, 503, 504) and attempt < 4:
            wait = 20 * (attempt + 1)
            print(f"  AI service busy ({response.status_code}); retrying in {wait}s")
            time.sleep(wait)
            continue
        if not response.ok:
            sys.exit(f"AI request failed ({response.status_code}): {response.text[:500]}")
        data = response.json()
        if provider == "gemini":
            parts = data["candidates"][0]["content"]["parts"]
            return "".join(p.get("text", "") for p in parts if not p.get("thought"))
        return data["choices"][0]["message"]["content"]
    sys.exit("AI service kept failing.")


def parse_json(text: str) -> dict:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    return json.loads(text[start:end + 1])


def validate(script: dict, work: Path, min_lines: int | None = None) -> list[str]:
    path = work / "candidate-script.json"
    path.write_text(json.dumps(script, indent=2), encoding="utf-8")
    cmd = ["node", "scripts/story-tool.mjs", "validate", str(path)] + ([str(min_lines)] if min_lines else [])
    result = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    path.unlink()
    try:
        return json.loads(result.stdout.strip().splitlines()[-1])["errors"]
    except (IndexError, ValueError, KeyError):
        return [f"Validator crashed: {result.stderr.strip()[-1000:]}"]


def pick_topic(history: list[dict]) -> str:
    """Asks the AI for one topic idea, re-rolling it (not the full script) if it looks like a repeat."""
    theme = os.environ.get("CHANNEL_THEME", "short feel-good animated stories with a fun fact or a life lesson")
    avoid_source = {h.get("title") for h in history if h.get("title")} | {h.get("topic") for h in history if h.get("topic")}
    avoid = sorted(a for a in avoid_source if a)[-60:]
    system_prompt = (f"You invent single-sentence video topics for a YouTube channel about {theme}. Reply with ONE "
                      'JSON object only: {"topic": str}. The topic is a short, concrete, catchy premise (not just '
                      "the theme restated) for a family-friendly animated story.")
    avoid_text = "\n".join(f"- {t}" for t in avoid) or "- (none yet)"
    messages = [{"role": "user", "text": f"Invent a fresh topic. Do not repeat or closely resemble these previous "
                                          f"videos:\n{avoid_text}"}]
    for attempt in range(1, 6):
        reply = ask_llm(messages, system_prompt)
        try:
            topic = str(parse_json(reply)["topic"]).strip()
        except (ValueError, KeyError, TypeError, AttributeError):
            topic = ""
        duplicate = find_similar(topic, history) if topic else None
        if topic and not duplicate:
            return topic
        print(f"  Topic idea rejected (attempt {attempt}): {topic or 'invalid reply'}"
              + (f" - too similar to {describe(duplicate)}" if duplicate else ""))
        messages += [
            {"role": "assistant", "text": reply},
            {"role": "user", "text": f'"{topic}" is too similar to an earlier video, {describe(duplicate)}. Invent '
                                      "a clearly different topic." if duplicate else
                                      'Reply with a valid {"topic": str} JSON object.'},
        ]
    sys.exit("The AI could not invent a sufficiently different topic. Try --topic with your own idea.")


def write_script(topic: str, work: Path, minutes: float, min_lines: int) -> dict:
    system_prompt = build_system_prompt(minutes)
    messages = [{"role": "user", "text": f"Write a new story for this topic: {topic}"}]
    # Longer videos need more lines than a lighter model reliably writes in one shot, so allow more rounds.
    attempts = MAX_ATTEMPTS if minutes <= SHORTS_MAX_MINUTES else MAX_ATTEMPTS + 3
    for attempt in range(1, attempts + 1):
        print(f"  Writing script (attempt {attempt})...")
        reply = ask_llm(messages, system_prompt)
        try:
            result = parse_json(reply)
            errors = validate(result["script"], work, min_lines) if "script" in result and "youtube" in result \
                else ['Reply must have "youtube" and "script".']
        except (ValueError, KeyError, TypeError) as error:
            result, errors = None, [f"Reply was not valid JSON: {error}"]
        if not errors and result is not None:
            return result
        print("  Script problems:\n    " + "\n    ".join(errors[:10]))
        too_short_only = result is not None and len(errors) == 1 and errors[0].startswith("Needs at least")
        if too_short_only:
            # Ask it to extend the draft it already wrote instead of risking a full rewrite going backwards.
            current_lines = sum(len(scene.get("lines", [])) for scene in result["script"].get("scenes", []))
            more_scenes = max(2, round((min_lines - current_lines) / 2.3))
            feedback = (f"Good so far, but it only has {current_lines} lines and needs at least {min_lines}. Keep "
                        f"every existing scene exactly as written, then add about {more_scenes} new scenes that "
                        "continue the story (new places if it helps) to reach the target. Reply with the full "
                        "script: all the original scenes plus the new ones.")
        else:
            feedback = "Fix these problems and reply with the full corrected JSON:\n" + "\n".join(errors)
        messages += [
            {"role": "assistant", "text": reply},
            {"role": "user", "text": feedback},
        ]
    sys.exit("The AI could not produce a valid script. Try again, use a different topic, or a shorter --length.")


# ---------------------------------------------------------------- YouTube

UPLOAD_SCOPE = ["https://www.googleapis.com/auth/youtube.upload"]


def youtube_credentials():
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow

    http_session()  # enables the Windows certificate store
    token_path = SECRETS / "youtube-token.json"
    client_path = SECRETS / "client_secret.json"
    creds = Credentials.from_authorized_user_file(str(token_path), UPLOAD_SCOPE) if token_path.exists() else None
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    if not creds or not creds.valid:
        if not client_path.exists():
            sys.exit(f"Missing {client_path}. Follow 'YouTube upload setup' in README.md.")
        creds = InstalledAppFlow.from_client_secrets_file(str(client_path), UPLOAD_SCOPE).run_local_server(port=0)
    SECRETS.mkdir(exist_ok=True)
    token_path.write_text(creds.to_json(), encoding="utf-8")
    return creds


def upload_to_youtube(video: Path, thumbnail: Path | None, meta: dict, seconds: float) -> dict:
    from google.auth.transport.requests import AuthorizedSession

    session = AuthorizedSession(youtube_credentials())
    description = meta.get("description", "").strip()
    if seconds <= 180 and "#shorts" not in description.lower():
        description += "\n\n#Shorts"
    tags, used = [], 0
    for tag in meta.get("tags", []):
        tag = str(tag).replace("<", "").replace(">", "").strip()
        if tag and used + len(tag) + 2 <= 450:
            tags.append(tag)
            used += len(tag) + 2
    body = {
        "snippet": {
            "title": meta["title"][:100],
            "description": description[:4900],
            "tags": tags,
            "categoryId": os.environ.get("YOUTUBE_CATEGORY_ID", "1"),
            "defaultLanguage": "en",
            "defaultAudioLanguage": "en",
        },
        "status": {
            "privacyStatus": os.environ.get("YOUTUBE_PRIVACY", "public"),
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": False,
            "embeddable": True,
        },
    }
    size = video.stat().st_size
    start = session.post(
        "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status",
        json=body,
        headers={"X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(size)},
    )
    if not start.ok:
        sys.exit(f"YouTube rejected the upload ({start.status_code}): {start.text[:800]}")
    with video.open("rb") as handle:
        result = session.put(start.headers["Location"], data=handle, headers={"Content-Type": "video/mp4"}, timeout=3600)
    if not result.ok:
        sys.exit(f"YouTube upload failed ({result.status_code}): {result.text[:800]}")
    uploaded = result.json()
    if thumbnail and thumbnail.exists():
        thumb = session.post(
            f"https://www.googleapis.com/upload/youtube/v3/thumbnails/set?videoId={uploaded['id']}",
            data=thumbnail.read_bytes(), headers={"Content-Type": "image/jpeg"},
        )
        if not thumb.ok:
            print(f"  Thumbnail not set ({thumb.status_code}); custom thumbnails need a phone-verified channel.")
    return uploaded


# ---------------------------------------------------------------- pipeline

def run(cmd: list[str]) -> str:
    result = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode != 0:
        sys.exit(f"Command failed: {' '.join(cmd)}\n{result.stdout[-2000:]}\n{result.stderr[-2000:]}")
    return result.stdout


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:50] or "video"


def parse_length(value: str) -> tuple[str, float]:
    """Returns (orientation, target_minutes). orientation is "short" (portrait) or "long" (landscape)."""
    presets = {"short": 1.25, "long": 4.5}
    if value in presets:
        return value, presets[value]
    try:
        minutes = float(value)
    except ValueError:
        sys.exit(f'--length must be "short", "long", or a number of minutes (got "{value}").')
    if minutes <= 0:
        sys.exit("--length minutes must be greater than 0.")
    return ("short" if minutes <= SHORTS_MAX_MINUTES else "long"), minutes


def next_topic() -> str | None:
    if TOPICS.exists():
        for line in TOPICS.read_text(encoding="utf-8-sig").splitlines():
            if line.strip() and not line.strip().startswith("#"):
                return line.strip()
    return None


def remove_topic(topic: str) -> None:
    if TOPICS.exists():
        lines = TOPICS.read_text(encoding="utf-8-sig").splitlines()
        if topic in [line.strip() for line in lines]:
            index = [line.strip() for line in lines].index(topic)
            del lines[index]
            TOPICS.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")


SIMILARITY_THRESHOLD = 0.68


def normalize_title(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", text.lower()).strip()


def find_similar(candidate: str, history: list[dict]) -> dict | None:
    """Returns the closest earlier video if its title or topic looks like a repeat of `candidate`."""
    target = normalize_title(candidate)
    if not target:
        return None
    best, best_ratio = None, 0.0
    for entry in history:
        for value in (entry.get("title"), entry.get("topic")):
            if not value:
                continue
            ratio = difflib.SequenceMatcher(None, target, normalize_title(value)).ratio()
            if ratio > best_ratio:
                best, best_ratio = entry, ratio
    return best if best_ratio >= SIMILARITY_THRESHOLD else None


def describe(entry: dict) -> str:
    bits = [f'"{entry["title"]}"', entry.get("date", "")[:10]]
    if entry.get("url"):
        bits.append(entry["url"])
    return " ".join(bit for bit in bits if bit)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--topic")
    parser.add_argument("--script-file", help="use an existing script JSON instead of the AI")
    parser.add_argument("--voice", help="narrator voice, e.g. piper:en_GB-alan-medium (default from .env or Ryan)")
    parser.add_argument("--length", default="short",
                        help='"short" (~1-1.5 min portrait Short, default), "long" (~4-5 min landscape video), '
                             'or a custom number of minutes, e.g. "8"')
    parser.add_argument("--resolution", choices=["1080", "720"], default="1080")
    parser.add_argument("--no-upload", action="store_true")
    parser.add_argument("--force", action="store_true",
                        help="generate even if the topic/title looks like a repeat of an earlier video")
    parser.add_argument("--auth-only", action="store_true", help="log in to YouTube and save the token")
    args = parser.parse_args()
    load_env()

    if args.auth_only:
        youtube_credentials()
        print(f"YouTube login saved to {SECRETS / 'youtube-token.json'}")
        return

    orientation, minutes = parse_length(args.length)
    min_lines = min_lines_for(minutes)
    history = json.loads(HISTORY.read_text(encoding="utf-8")) if HISTORY.exists() else []
    from_file = args.topic is None and args.script_file is None
    topic = args.topic or (next_topic() if from_file else None)
    AUTO_DIR.mkdir(parents=True, exist_ok=True)
    scratch = AUTO_DIR / "_work"
    scratch.mkdir(exist_ok=True)

    if args.script_file:
        script = json.loads(Path(args.script_file).read_text(encoding="utf-8-sig"))
        if not args.force:
            duplicate = find_similar(script.get("title", ""), history)
            if duplicate:
                sys.exit(f"A similar video already exists: {describe(duplicate)}. Re-run with --force to make it anyway.")
        print(f"1/5 Script  ({args.script_file})")
        errors = validate(script, scratch, min_lines)
        if errors:
            sys.exit("Script problems:\n  " + "\n  ".join(errors))
        result = {"script": script, "youtube": {"title": script["title"], "description": script["title"], "tags": []}}
    else:
        if topic and not args.force:
            duplicate = find_similar(topic, history)
            if duplicate:
                sys.exit(f"A similar video already exists: {describe(duplicate)}. Pick a different topic, "
                          "or re-run with --force to make it anyway.")
        if not topic:
            print("1/5 Script  (AI is choosing a topic...)")
            topic = pick_topic(history)
        print(f"1/5 Script  ({topic})")
        result = write_script(topic, scratch, minutes, min_lines)
    script, meta = result["script"], result["youtube"]
    script.pop("shotSeconds", None)
    script["voice"] = args.voice or os.environ.get("NARRATION_VOICE") or script.get("voice") or "piper:en_US-ryan-medium"
    script.setdefault("voiceSpeed", float(os.environ.get("NARRATION_SPEED", "1.05")))

    slug = f"{dt.date.today():%Y-%m-%d}-{slugify(meta['title'])}"
    work = AUTO_DIR / slug
    work.mkdir(parents=True, exist_ok=True)
    (work / "script.json").write_text(json.dumps(script, indent=2), encoding="utf-8")
    (work / "youtube.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(f"    {meta['title']}  ->  {work.relative_to(ROOT)}")

    print("2/5 Narration")
    from create_narration import generate_narration

    audio_rel = f"audio/auto/{slug}"
    generate_narration(script, ROOT / "public" / audio_rel, work / "timings.json", work / "transcript.txt")

    print("3/5 Render")
    if orientation == "long":
        width, height = ("1920", "1080") if args.resolution == "1080" else ("1280", "720")
    else:
        width, height = ("1080", "1920") if args.resolution == "1080" else ("720", "1280")
    info = json.loads(run(["node", "scripts/story-tool.mjs", "build", str(work / "script.json"),
                           str(work / "timings.json"), audio_rel, str(work / "story.json"), width, height]).strip().splitlines()[-1])
    video, thumbnail = work / "video.mp4", work / "thumbnail.jpg"
    run(["node", "scripts/render.mjs", "--props", str(work / "story.json"), "--output", str(video),
         "--concurrency", os.environ.get("RENDER_CONCURRENCY", "1")])
    run(["node", "scripts/render.mjs", "--props", str(work / "story.json"), "--output", str(thumbnail),
         "--frame", str(int(info["seconds"] * 30 * 0.3))])
    print(f"    {video.relative_to(ROOT)}  ({info['seconds']}s, {info['shots']} shots)")

    entry = {"date": dt.datetime.now().isoformat(timespec="seconds"), "title": meta["title"], "topic": topic,
             "slug": slug, "length": orientation, "targetMinutes": minutes, "seconds": info["seconds"],
             "resolution": f"{width}x{height}"}
    if args.no_upload:
        print("4/5 Upload skipped (--no-upload)")
    else:
        print("4/5 Upload to YouTube")
        uploaded = upload_to_youtube(video, thumbnail, meta, info["seconds"])
        video_url = f"https://www.youtube.com/{'shorts/' if info['seconds'] <= 180 else 'watch?v='}{uploaded['id']}"
        entry.update(videoId=uploaded["id"], url=video_url,
                     privacy=uploaded.get("status", {}).get("privacyStatus"))
        print(f"    {entry['url']}  ({entry['privacy']})")
        wanted = os.environ.get("YOUTUBE_PRIVACY", "public")
        if entry["privacy"] != wanted:
            print(f"    Note: YouTube set this video to {entry['privacy']}. Unverified API projects can only upload "
                  "private videos until Google approves the project (see README).")
        if topic and from_file:
            remove_topic(topic)

    print("5/5 Done")
    history.append(entry)
    HISTORY.write_text(json.dumps(history, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
