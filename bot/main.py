import os
import re
import json
import time
import base64
import random
import requests
import anthropic
from datetime import datetime, timezone
from PIL import Image, ImageDraw, ImageFont, ImageOps
from io import BytesIO

# ── Credentials ──────────────────────────────────────────────
IG_TOKEN      = os.environ["INSTAGRAM_ACCESS_TOKEN"]
IG_USER_ID    = os.environ["INSTAGRAM_USER_ID"]
ANTHROPIC_KEY = os.environ["ANTHROPIC_API_KEY"]
PEXELS_KEY    = os.environ["PEXELS_API_KEY"]
NOTION_TOKEN  = os.environ.get("NOTION_TOKEN")        # optional — logging only
NOTION_DB_ID  = os.environ.get("NOTION_DATABASE_ID")  # optional — logging only

anthropic_client = anthropic.Anthropic(api_key=ANTHROPIC_KEY)

W, H   = 1080, 1080
RED    = (212, 43, 43)
WHITE  = (255, 255, 255)
GRAY   = (150, 150, 150)
LGRAY  = (90, 90, 90)
DARK   = (13, 13, 13)
DARKER = (8, 8, 8)

# ── Used-topics state (local file, committed back by CI) ─────
# Notion logging used to be the source of truth here, but its writes were
# failing (HTTP 400), so the dedup always saw an empty history and repeated
# topics. State now lives in a committed JSON file — reliable and self-contained.
STATE_FILE = os.path.join(os.path.dirname(__file__), "posted_topics.json")

def _load_used_topics():
    """Read posted topics in use-order (oldest first, most recent last)."""
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        items = data if isinstance(data, list) else data.get("topics", [])
    except (FileNotFoundError, json.JSONDecodeError):
        return []
    seen, out = set(), []
    for t in items:
        if t not in seen:
            seen.add(t)
            out.append(t)
    return out

def _record_used_topic(topic):
    """Record a freshly posted topic, moving it to the end (most-recent) for recency."""
    used = _load_used_topics()
    if topic in used:
        used.remove(topic)
    used.append(topic)
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(used, f, indent=2, ensure_ascii=False)
    print(f"📒 Recorded topic — history now {len(used)} entries")

# ── Topic bank ───────────────────────────────────────────────
# Each topic has a category ("cat") used to avoid posting two similar themes
# back-to-back. Existing strings are kept verbatim so prior history still matches.
TOPICS = [
    # swim-technique
    {"t": "3 drills to improve freestyle technique for young swimmers", "cat": "swim-technique"},
    {"t": "How to do a perfect flip turn — step by step for kids", "cat": "swim-technique"},
    {"t": "How to improve your child's breaststroke in one week", "cat": "swim-technique"},
    {"t": "5 kick drills every young swimmer needs to master", "cat": "swim-technique"},
    {"t": "How to teach proper breathing in freestyle to young swimmers", "cat": "swim-technique"},
    {"t": "Best backstroke drills for kids who are just starting out", "cat": "swim-technique"},
    {"t": "How to fix sinking legs in freestyle for young swimmers", "cat": "swim-technique"},
    {"t": "Streamline off every wall: free speed for young swimmers", "cat": "swim-technique"},
    {"t": "Bilateral breathing drills for developing swimmers", "cat": "swim-technique"},
    {"t": "Butterfly timing basics for young swimmers", "cat": "swim-technique"},
    {"t": "Common backstroke mistakes and how to correct them", "cat": "swim-technique"},
    # waterpolo-skill
    {"t": "3 water polo passing drills every beginner needs", "cat": "waterpolo-skill"},
    {"t": "5 water polo tips for beginners aged 8-12", "cat": "waterpolo-skill"},
    {"t": "How to prepare for your first water polo tryout", "cat": "waterpolo-skill"},
    {"t": "Water polo shooting technique for beginners aged 8-12", "cat": "waterpolo-skill"},
    {"t": "Eggbeater kick: building a strong water polo base", "cat": "waterpolo-skill"},
    {"t": "How to improve your water polo passing accuracy", "cat": "waterpolo-skill"},
    {"t": "Defensive positioning basics for young water polo players", "cat": "waterpolo-skill"},
    {"t": "How to read the game as a young water polo player", "cat": "waterpolo-skill"},
    # fitness
    {"t": "Morning swim workout for youth athletes", "cat": "fitness"},
    {"t": "Water polo fitness drills you can do at home", "cat": "fitness"},
    {"t": "Dryland exercises that make young swimmers faster", "cat": "fitness"},
    {"t": "Core strength routine for youth aquatic athletes", "cat": "fitness"},
    {"t": "Building endurance for young swimmers without burnout", "cat": "fitness"},
    # mindset
    {"t": "Mental toughness tips for young water polo players", "cat": "mindset"},
    {"t": "How water polo builds leadership skills in kids", "cat": "mindset"},
    {"t": "How to handle race-day nerves as a young athlete", "cat": "mindset"},
    {"t": "Building confidence after a tough meet", "cat": "mindset"},
    {"t": "Goal setting for youth aquatic athletes", "cat": "mindset"},
    # nutrition
    {"t": "Nutrition tips for youth aquatic athletes", "cat": "nutrition"},
    {"t": "Pre-practice snacks that fuel young swimmers", "cat": "nutrition"},
    {"t": "Hydration tips for youth aquatic athletes", "cat": "nutrition"},
    # parent
    {"t": "Top 5 swimming mistakes parents don't notice", "cat": "parent"},
    {"t": "Why starting swimming early gives kids a lifelong advantage", "cat": "parent"},
    {"t": "How to choose the right swim program for your child", "cat": "parent"},
    {"t": "What to expect in your child's first competitive swim season", "cat": "parent"},
    {"t": "Signs your child is ready to move up a swim group", "cat": "parent"},
    # safety
    {"t": "Water safety habits every young swimmer should know", "cat": "safety"},
    {"t": "Why kids should learn to swim before playing water polo", "cat": "safety"},
    # recruiting
    {"t": "How to get a water polo scholarship to a US college", "cat": "recruiting"},
    {"t": "What NCAA recruiters look for in a water polo athlete", "cat": "recruiting"},
    {"t": "College recruitment timeline for youth swimmers", "cat": "recruiting"},
    {"t": "How to build a recruiting profile for water polo by age 14", "cat": "recruiting"},
    {"t": "How to make a standout water polo recruiting video", "cat": "recruiting"},
    {"t": "Balancing academics and aquatic sports for college-bound athletes", "cat": "recruiting"},
]

# Extend the bank from an optional external file (keeps main.py lean and lets the
# topic list grow to hundreds without touching code). Inline list above is the
# always-present base so prior post history keeps matching.
_TOPICS_FILE = os.path.join(os.path.dirname(__file__), "topics.json")
try:
    with open(_TOPICS_FILE, "r", encoding="utf-8") as _f:
        _extra = json.load(_f)
    _seen = {e["t"] for e in TOPICS}
    for _e in _extra:
        if isinstance(_e, dict) and _e.get("t") and _e["t"] not in _seen:
            TOPICS.append({"t": _e["t"], "cat": _e.get("cat", "general")})
            _seen.add(_e["t"])
except (FileNotFoundError, json.JSONDecodeError):
    pass

def _topic_category(topic):
    for e in TOPICS:
        if e["t"] == topic:
            return e["cat"]
    return None

# ── Fonts ─────────────────────────────────────────────────────
_FONT_CACHE: dict = {}

_FONT_URLS = {
    "bold":      "https://github.com/google/fonts/raw/main/ofl/poppins/Poppins-Bold.ttf",
    "extrabold": "https://github.com/google/fonts/raw/main/ofl/poppins/Poppins-ExtraBold.ttf",
    "regular":   "https://github.com/google/fonts/raw/main/ofl/poppins/Poppins-Regular.ttf",
}
_FONT_SYSTEM = {
    "bold":      ["/System/Library/Fonts/Helvetica.ttc",
                  "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
                  "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"],
    "extrabold": ["/System/Library/Fonts/Helvetica.ttc",
                  "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"],
    "regular":   ["/System/Library/Fonts/Helvetica.ttc",
                  "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
                  "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"],
}

def _font_path(weight="bold"):
    cache = f"/tmp/swimnexar_{weight}.ttf"
    if os.path.exists(cache):
        return cache
    for p in _FONT_SYSTEM[weight]:
        if os.path.exists(p):
            return p
    try:
        r = requests.get(_FONT_URLS[weight], timeout=20)
        if r.status_code == 200:
            with open(cache, "wb") as f:
                f.write(r.content)
            return cache
    except Exception:
        pass
    return None

def _font(size, weight="bold"):
    key = (size, weight)
    if key not in _FONT_CACHE:
        p = _font_path(weight)
        try:
            _FONT_CACHE[key] = ImageFont.truetype(p, size) if p else ImageFont.load_default()
        except Exception:
            _FONT_CACHE[key] = ImageFont.load_default()
    return _FONT_CACHE[key]

# ── Logo ──────────────────────────────────────────────────────
_LOGO_CACHE: dict = {}

def _logo(width=160):
    if width in _LOGO_CACHE:
        return _LOGO_CACHE[width]
    try:
        local = os.path.join(os.path.dirname(__file__), "assets", "logo.png")
        if os.path.exists(local):
            img = Image.open(local).convert("RGBA")
        else:
            r = requests.get(
                "https://swimnexar.com/wp-content/uploads/2025/10/header-title-scaled-129x47.png",
                timeout=10)
            img = Image.open(BytesIO(r.content)).convert("RGBA")
        # Make all visible pixels white (logo is dark, we need it white on dark bg)
        img.putdata([(255, 255, 255, p[3]) if p[3] > 10 else (0, 0, 0, 0)
                     for p in img.getdata()])
        h = int(img.height * width / img.width)
        result = img.resize((width, h), Image.LANCZOS)
        _LOGO_CACHE[width] = result
        return result
    except Exception as e:
        print(f"Logo load error: {e}")
        return None

def _paste_logo(img, x, y, width=155):
    lg = _logo(width)
    if lg:
        img.paste(lg, (x, y), lg)

# ── Drawing helpers ───────────────────────────────────────────
def _wrap(draw, text, font, max_w):
    words = text.split()
    lines, line = [], ""
    for w in words:
        test = (line + " " + w).strip()
        if draw.textlength(test, font=font) < max_w:
            line = test
        else:
            lines.append(line)
            line = w
    lines.append(line)
    return [l for l in lines if l]

def _dots(draw, total, active, cx, y, r=6, gap=22):
    sx = cx - ((total - 1) * gap) // 2
    for i in range(total):
        fill = RED if i == active else LGRAY
        bx = sx + i * gap
        draw.ellipse([bx - r, y - r, bx + r, y + r], fill=fill)

# ── Step 1: Generate content with Claude ─────────────────────
RECENT_TOPIC_BLOCK = 8   # don't reuse a topic seen in the last N posts
RECENT_CAT_BLOCK   = 2    # don't reuse a category used in the last N posts

def _pick_topic():
    import random
    override = os.environ.get("TOPIC_OVERRIDE", "").strip()
    if override:
        print(f"📌 Using manual topic override: {override}")
        return override
    used = _load_used_topics()                 # oldest → most recent
    used_set = set(used)
    recent_titles = set(used[-RECENT_TOPIC_BLOCK:])
    recent_cats = {_topic_category(t) for t in used[-RECENT_CAT_BLOCK:]}
    recent_cats.discard(None)
    print(f"📋 Topic history: {len(used)} posts · bank {len(TOPICS)} · "
          f"avoid cats {sorted(recent_cats)}")

    never = [e for e in TOPICS if e["t"] not in used_set]
    not_recent = [e for e in TOPICS if e["t"] not in recent_titles]

    # Preference tiers (most desirable first):
    tiers = [
        [e for e in never if e["cat"] not in recent_cats],       # fresh topic + fresh category
        never,                                                    # fresh topic (any category)
        [e for e in not_recent if e["cat"] not in recent_cats],   # old but not recent + fresh category
        not_recent,                                               # anything not in the last 8 posts
        TOPICS,                                                    # absolute last resort
    ]
    pool = next((t for t in tiers if t), TOPICS)
    return random.choice(pool)["t"]

def _is_waterpolo(topic):
    return "water polo" in topic.lower()

def generate_content():
    print("🤖 Generating content with Claude...")
    topic = _pick_topic()
    waterpolo = _is_waterpolo(topic)
    ages  = "7–18" if waterpolo else "5–18"
    sport = "water polo" if waterpolo else "swimming"
    prompt = f"""You are a social media expert for Nexar Aquatic Academy in Wesley Chapel, FL.
You must create a post about this specific topic: "{topic}"
We coach youth water polo (ages 7-18) and swim team (ages 5-18).
Always refer to the academy as "Nexar Aquatic Academy" — never "Nexar Water Polo Club", "Nexar Swim Team", or any other variation.
Brand voice: professional, warm, and knowledgeable. Like an experienced coach who genuinely cares about each athlete's development. Confident but never arrogant.
IMPORTANT: All content must be written in American English only. Target audience is American parents and youth athletes.

Style rules:
- Write in complete, grammatically correct sentences — no fragments, no slang
- Hook slide: bold statement or surprising fact, max 7 words, clear and polished
- Tip slides: lead with the action, then explain — specific and concrete (say "6 kicks per arm stroke" not "kick properly")
- Skip filler phrases like "it's important to", "make sure to", "don't forget"
- Refer to athletes as "young athletes", "swimmers", or "players" — never "your kids", "your child", "your athlete"
- Do NOT address parents directly ("you as a parent", "your child needs") — share knowledge as a coach, not as a teacher lecturing
- Write as if sharing expertise with the community, not giving instructions to parents
- CTA slide: warm and welcoming, never pushy or salesy

Return ONLY valid JSON with this exact structure:
{{
  "topic": "{topic}",
  "slides": [
    {{"title": "Hook headline (max 7 words)", "body": ""}},
    {{"title": "Short tip title (max 6 words)", "body": "1-2 sentences max — concrete and specific"}},
    {{"title": "Short tip title (max 6 words)", "body": "1-2 sentences max — concrete and specific"}},
    {{"title": "Short tip title (max 6 words)", "body": "1-2 sentences max — concrete and specific"}},
    {{"title": "Come Try It Free", "body": "First practice FREE · Ages {ages} · Land O' Lakes & Wesley Chapel, FL · swimnexar.com"}}
  ],
  "caption": "2-3 short sentences max. One hook, one value line, one CTA (e.g. 'First practice is free — link in bio'). No long paragraphs. Hashtags on a new line: #waterpolo #swimming #youthsports #swimteam #wesleychapel #florida #aquatics #swimnexar #collegeprep #scholarship",
  "pexels_query": "2-4 word real-photo search query for a stock photo site, matching the sport ({sport}) and topic. It must return action photos of a visible athlete — e.g. 'water polo match', 'freestyle swimmer racing', 'swimmer underwater', 'competitive swimming'. Do NOT use the word 'pool' on its own (it returns billiards photos) and avoid equipment-only terms like 'lane ropes'. No people's names, no text overlays."
}}"""

    for attempt in range(3):
        response = anthropic_client.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=2000,
            messages=[{"role": "user", "content": prompt}]
        )
        text = response.content[0].text.strip()
        # Extract JSON block robustly
        match = re.search(r'\{.*\}', text, re.DOTALL)
        if match:
            text = match.group()
        elif text.startswith("```"):
            text = text.split("```")[1]
            if text.startswith("json"):
                text = text[4:]
        try:
            content = json.loads(text.strip())
            # Normalize brand name everywhere
            brand_fix = re.compile(r'Nexar (Water Polo Club|Swim Team|Water Polo Team|Aquatics)', re.IGNORECASE)
            content["caption"] = brand_fix.sub("Nexar Aquatic Academy", content["caption"])
            return content
        except json.JSONDecodeError as e:
            print(f"JSON parse error (attempt {attempt+1}): {e}")
            if attempt == 2:
                raise

# ── Step 2: Fetch a real cover photo from Pexels ─────────────
# Note: avoid the bare word "pool" — Pexels returns billiards photos for it.
_PEXELS_FALLBACKS = {
    True:  ["water polo match", "water polo players", "water polo game", "water polo athlete",
            "waterpolo", "water polo ball", "water polo training"],
    False: ["competitive swimmer", "swimmer racing", "freestyle swimming", "swimming competition",
            "swimmer underwater", "swimming training"],
}

def _http_get(url, *, headers=None, params=None, timeout=20, attempts=3):
    """GET with retries so a single network hiccup (e.g. Pexels timeout) doesn't kill the post."""
    last = None
    for i in range(attempts):
        try:
            return requests.get(url, headers=headers, params=params, timeout=timeout)
        except requests.RequestException as e:
            last = e
            host = url.split("//")[-1].split("/")[0]
            print(f"    {host} request failed ({e}) — retry {i + 1}/{attempts}")
            time.sleep(2 * (i + 1))
    raise last

def _pexels_search(query, pages=2, per_page=30):
    """Fetch several pages so the candidate pool is large (avoids repeating covers).

    Network-resilient: on repeated failure for a query, return what we have (or
    empty) instead of raising — other queries still supply candidates.
    """
    photos = []
    for page in range(1, pages + 1):
        try:
            r = _http_get(
                "https://api.pexels.com/v1/search",
                headers={"Authorization": PEXELS_KEY},
                params={"query": query, "per_page": per_page, "orientation": "landscape", "page": page},
                timeout=20,
            )
        except requests.RequestException as e:
            print(f"  ⚠️ Pexels search '{query}' failed after retries ({e}) — skipping this query")
            break
        batch = r.json().get("photos", [])
        photos += batch
        if len(batch) < per_page:
            break  # reached the last page for this query
    return photos

def _photo_fits(photo, topic, sport):
    """Ask Claude (vision) whether this photo actually matches the post."""
    try:
        thumb = requests.get(photo["src"]["medium"], timeout=15).content
        b64 = base64.standard_b64encode(thumb).decode()
        if sport == "water polo":
            criteria = (
                f'This photo will be the cover of a youth water polo social post titled "{topic}". '
                f'Answer YES ONLY if it clearly shows HUMAN water polo players actually playing in a '
                f'pool: a person wearing a water polo cap and/or a person holding/throwing a water '
                f'polo ball, ideally several players competing (attackers and defenders battling). '
                f'Answer NO for: any animal (dolphin, etc.), a toy or inflatable, a lone lap swimmer, '
                f'just a leg/arm or body part, diving or starts, an empty pool, lane ropes, horse '
                f'polo, billiards, open water, or any scene without clear human water polo action. '
                f'No overlaid text or watermarks. Reply with only YES or NO.'
            )
        else:
            criteria = (
                f'This photo will be the cover image of a youth {sport} social media post '
                f'titled "{topic}". Answer YES only if ALL of these hold: '
                f'(1) it clearly shows at least one real {sport} athlete actively swimming in the '
                f'water — a visible person in action, not an empty pool, lane ropes, equipment, or '
                f'water alone; '
                f'(2) it genuinely depicts swimming (not billiards, not a hot tub/spa, not a beach '
                f'or open water leisure scene); '
                f'(3) a HUMAN swimmer (no animals/dolphins), no babies/bathtubs, no unrelated '
                f'objects, no overlaid text or watermarks. '
                f'Otherwise answer NO. Reply with only YES or NO.'
            )
        resp = anthropic_client.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=10,
            messages=[{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b64}},
                {"type": "text", "text": criteria},
            ]}],
        )
        ans = resp.content[0].text.strip().upper()
        print(f"    vision check: {ans[:3]} — {photo.get('url', '')}")
        return ans.startswith("Y")
    except Exception as e:
        print(f"    vision check failed ({e}) — accepting photo")
        return True

# Used-photos state (committed back by CI) so the same cover never repeats.
PHOTO_STATE_FILE = os.path.join(os.path.dirname(__file__), "used_photos.json")

def _load_used_photos():
    """Return used photo IDs in use-order (oldest first, most recent last)."""
    try:
        with open(PHOTO_STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        ids = data if isinstance(data, list) else data.get("ids", [])
    except (FileNotFoundError, json.JSONDecodeError):
        return []
    seen, out = set(), []
    for i in ids:
        if i not in seen:
            seen.add(i)
            out.append(i)
    return out

def _record_used_photo(photo_id):
    used = _load_used_photos()
    if photo_id in used:
        used.remove(photo_id)   # move to the end so it counts as most-recent
    used.append(photo_id)
    with open(PHOTO_STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(used, f, indent=2)
    print(f"📸 Recorded photo {photo_id} — {len(used)} photos used so far")

def _download(photo):
    r = _http_get(photo["src"]["large2x"], timeout=30)
    return Image.open(BytesIO(r.content)).convert("RGB")

def fetch_cover_photo(query, is_waterpolo, topic):
    """Pick a Pexels photo that (a) hasn't been used before and (b) vision-fits the post.

    Returns (Image, photo_id). The id is recorded only after a successful post.
    """
    sport = "water polo" if is_waterpolo else "swimming"
    # Manual photo override: use one specific, pre-approved Pexels photo id.
    override = os.environ.get("PHOTO_OVERRIDE", "").strip()
    if override:
        print(f"📌 Using manual photo override: {override}")
        r = _http_get(f"https://api.pexels.com/v1/photos/{override}",
                      headers={"Authorization": PEXELS_KEY}, timeout=20)
        photo = r.json()
        return _download(photo), photo["id"]
    used = _load_used_photos()           # oldest → most-recent
    used_set = set(used)
    recent = set(used[-8:])              # last 8 posts — never repeat these back-to-back
    print(f"📷 Searching Pexels: {query}  (avoiding {len(used_set)} already-used photos)")
    candidates = _pexels_search(query)
    for fb in _PEXELS_FALLBACKS[is_waterpolo]:
        print(f"  Adding fallback query: {fb}")
        candidates += _pexels_search(fb)
    # De-dup this candidate list by photo id
    seen, uniq = set(), []
    for p in candidates:
        if p["id"] not in seen:
            seen.add(p["id"])
            uniq.append(p)
    if not uniq:
        raise RuntimeError(f"Pexels returned no photos for '{query}' or fallbacks")
    random.shuffle(uniq)

    def _first_passing(cands):
        for p in cands:
            if _photo_fits(p, topic, sport):
                return p
        return None

    fresh = [p for p in uniq if p["id"] not in used_set]
    # 1) Prefer a never-used photo that passes vision.
    chosen = _first_passing(fresh[:15])
    if chosen is None:
        # 2) Pool exhausted: reuse, but avoid the last 8 posts so covers don't repeat back-to-back.
        print("  ⚠️ No fresh photo passed the vision check — reusing an older (non-recent) photo")
        older = [p for p in uniq if p["id"] in used_set and p["id"] not in recent]
        random.shuffle(older)
        chosen = (_first_passing(older)
                  or _first_passing([p for p in uniq if p["id"] in used_set])
                  or (fresh or uniq)[0])

    if chosen["id"] in used_set:
        print(f"  ⚠️ Reusing photo {chosen['id']} (fresh pool exhausted)")
    print(f"  ✅ Chosen: photo {chosen['id']} by {chosen.get('photographer', '?')} — {chosen.get('url', '')}")
    return _download(chosen), chosen["id"]

# ── Step 3: Create carousel slides ───────────────────────────
def _make_cover(slide, cover_img, total):
    """Slide 0: real photo background with logo + title overlay."""
    # Center-crop to square so landscape stock photos aren't squished.
    img = ImageOps.fit(cover_img, (W, H), Image.LANCZOS, centering=(0.5, 0.4))

    # Dark gradient overlay — heavier at bottom for text legibility
    overlay = Image.new("RGBA", (W, H))
    ov_draw = ImageDraw.Draw(overlay)
    for y in range(H):
        t = y / H
        alpha = int(80 + 140 * t)   # 80 at top → 220 at bottom
        ov_draw.line([(0, y), (W, y)], fill=(0, 0, 0, alpha))
    img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")
    draw = ImageDraw.Draw(img)

    # Brand name — top left
    draw.text((44, 44), "NEXAR AQUATIC ACADEMY", font=_font(28, "bold"), fill=WHITE)

    # Red accent line — left edge of title area
    draw.rectangle([44, 340, 52, 490], fill=RED)

    # Title — large, bold
    title_font = _font(76, "extrabold")
    title_lines = _wrap(draw, slide["title"], title_font, W - 130)
    y = 350
    for line in title_lines[:3]:
        draw.text((68, y), line, font=title_font, fill=WHITE)
        y += 94

    # Bottom strip
    draw.rectangle([0, H - 72, W, H], fill=(0, 0, 0, 180))
    draw = ImageDraw.Draw(img)
    draw.text((44, H - 50), "swimnexar.com", font=_font(26, "regular"), fill=GRAY)

    # Dots — bottom right area
    _dots(draw, total, 0, W - 110, H - 36)

    return img.convert("RGB")

def _make_content_slide(slide, idx, total):
    """Slides 1–3: dark branded layout with faded number + logo."""
    img = Image.new("RGB", (W, H), DARK)
    draw = ImageDraw.Draw(img)

    # Faded giant number (design element)
    ghost = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(ghost)
    gd.text((-15, 150), str(idx), font=_font(380, "extrabold"), fill=(255, 255, 255, 16))
    img = Image.alpha_composite(img.convert("RGBA"), ghost).convert("RGB")
    draw = ImageDraw.Draw(img)

    # Top red bar
    draw.rectangle([0, 0, W, 6], fill=RED)

    # Slide counter — top left
    cnt_font = _font(28, "bold")
    draw.text((44, 26), f"{idx:02d}", font=cnt_font, fill=RED)
    offset = int(draw.textlength(f"{idx:02d}", font=cnt_font)) + 10
    draw.text((44 + offset, 26), f"/ {total - 1:02d}", font=cnt_font, fill=LGRAY)

    # Brand name — top right
    draw.text((W - 44, 26), "NEXAR AQUATIC ACADEMY", font=_font(24, "bold"), fill=WHITE, anchor="ra")

    # Title
    title_font = _font(66, "extrabold")
    title_lines = _wrap(draw, slide["title"], title_font, W - 100)
    y = 195
    for line in title_lines[:2]:
        draw.text((44, y), line, font=title_font, fill=WHITE)
        y += 82

    # Red accent line under title
    draw.rectangle([44, y + 14, 104, y + 19], fill=RED)
    y += 52

    # Body text
    if slide.get("body"):
        body_font = _font(34, "regular")
        for line in _wrap(draw, slide["body"], body_font, W - 90)[:7]:
            draw.text((44, y), line, font=body_font, fill=(165, 165, 165))
            y += 52

    # Bottom bar
    draw.rectangle([0, H - 72, W, H], fill=DARKER)
    draw.text((44, H - 50), "swimnexar.com", font=_font(24, "regular"), fill=LGRAY)
    _dots(draw, total, idx, W // 2, H - 36)

    return img

def _make_cta_slide(slide, total):
    """Last slide: CTA with centered logo + free trial pill."""
    img = Image.new("RGB", (W, H), (10, 8, 8))
    draw = ImageDraw.Draw(img)

    # Top red bar (thicker)
    draw.rectangle([0, 0, W, 10], fill=RED)

    # Logo — centered, bigger
    lg = _logo(210)
    if lg:
        lx = (W - 210) // 2
        img.paste(lg, (lx, 90), lg)
    draw = ImageDraw.Draw(img)

    # Title
    title_font = _font(72, "extrabold")
    draw.text((W // 2, 290), slide["title"], font=title_font, fill=WHITE, anchor="mm")

    # "FIRST PRACTICE FREE" pill
    pill_font = _font(30, "bold")
    pill_text = "FIRST PRACTICE FREE"
    pw = int(draw.textlength(pill_text, font=pill_font))
    px = (W - pw - 64) // 2
    draw.rounded_rectangle([px, 360, px + pw + 64, 420], radius=30, fill=RED)
    draw.text((W // 2, 390), pill_text, font=pill_font, fill=WHITE, anchor="mm")

    # Body details (skip swimnexar.com — shown separately below)
    body = slide.get("body", "")
    body_font = _font(32, "regular")
    y = 470
    for part in body.split("·"):
        part = part.strip()
        if part and "swimnexar.com" not in part:
            draw.text((W // 2, y), part, font=body_font, fill=(180, 180, 180), anchor="mm")
            y += 50

    # Website prominent
    draw.text((W // 2, y + 40), "swimnexar.com", font=_font(46, "bold"), fill=WHITE, anchor="mm")

    # Bottom
    draw.rectangle([0, H - 72, W, H], fill=DARKER)
    _dots(draw, total, total - 1, W // 2, H - 36)

    return img

def create_carousel_images(content, cover_img):
    images = []
    slides = content["slides"]
    total  = len(slides)

    for i, slide in enumerate(slides):
        if i == 0:
            img = _make_cover(slide, cover_img, total)
        elif i == total - 1:
            img = _make_cta_slide(slide, total)
        else:
            img = _make_content_slide(slide, i, total)

        path = f"/tmp/slide_{i}.jpg"
        img.save(path, "JPEG", quality=95)
        images.append(path)
        print(f"  Slide {i+1}/{total} saved")

    return images

# ── Step 4: Upload cover to public URL for Instagram API ─────
def _try_litterbox(path):
    with open(path, "rb") as f:
        r = requests.post(
            "https://litterbox.catbox.moe/resources/internals/api.php",
            data={"reqtype": "fileupload", "time": "72h"},
            files={"fileToUpload": ("cover.jpg", f, "image/jpeg")},
            timeout=30,
        )
    if r.status_code == 200 and r.text.strip().startswith("https://"):
        return r.text.strip()
    raise RuntimeError(f"litterbox: {r.status_code} {r.text[:100]}")

def _try_catbox(path):
    with open(path, "rb") as f:
        r = requests.post(
            "https://catbox.moe/user/api.php",
            data={"reqtype": "fileupload"},
            files={"fileToUpload": ("cover.jpg", f, "image/jpeg")},
            headers={"User-Agent": "swimnexar-bot/1.0"},
            timeout=30,
        )
    # catbox sometimes returns a non-200 status with a valid URL body — accept the URL.
    if r.text.strip().startswith("https://"):
        return r.text.strip()
    raise RuntimeError(f"catbox: {r.status_code} {r.text[:100]}")

def _try_tmpfiles(path):
    with open(path, "rb") as f:
        r = requests.post(
            "https://tmpfiles.org/api/v1/upload",
            files={"file": ("cover.jpg", f, "image/jpeg")},
            timeout=30,
        )
    if r.status_code == 200:
        url = r.json()["data"]["url"]            # e.g. https://tmpfiles.org/123/cover.jpg
        # Instagram needs the direct-download URL:
        return url.replace("tmpfiles.org/", "tmpfiles.org/dl/", 1)
    raise RuntimeError(f"tmpfiles: {r.status_code} {r.text[:100]}")

# uguu.se and 0x0.st were removed — both went offline/disabled uploads (Dec 2026).
_UPLOAD_HOSTS = [_try_catbox, _try_tmpfiles, _try_litterbox]

def _is_auth_error(err):
    """Detect an expired/invalid Instagram token (not generic media errors)."""
    msg = str(err.get("message", "")).lower()
    return (err.get("code") == 190
            or "access token" in msg
            or "session has expired" in msg
            or "session has been invalidated" in msg)

# ── Step 5: Post carousel to Instagram ───────────────────────
def _host_covers_on_github(images):
    """Commit the cover images to the repo and return raw.githubusercontent.com URLs.

    Free temp file-hosts (catbox/uguu/0x0/tmpfiles) are unreliable from GitHub's
    runners or serve content Instagram can't read. raw.githubusercontent.com is
    GitHub's own CDN — always up, correct image/jpeg content-type, IG-fetchable.
    """
    import subprocess, shutil
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    def git(*args):
        return subprocess.run(["git", "-C", repo, *args], check=True,
                              capture_output=True, text=True)
    covers = os.path.join(repo, "bot", "covers")
    shutil.rmtree(covers, ignore_errors=True)   # keep only the latest post's covers
    os.makedirs(covers, exist_ok=True)
    for i, path in enumerate(images):
        shutil.copy(path, os.path.join(covers, f"slide_{i}.jpg"))
    git("add", "-A", "bot/covers")
    git("-c", "user.name=Swimnexar Instagram Bot",
        "-c", "user.email=bot@swimnexar.com",
        "commit", "-m", "post: cover images")
    try:
        git("pull", "--rebase", "origin", "main")
    except subprocess.CalledProcessError:
        pass
    git("push", "origin", "HEAD:main")
    sha = git("rev-parse", "HEAD").stdout.strip()
    remote = git("config", "--get", "remote.origin.url").stdout.strip()
    slug = remote.split("github.com")[-1].lstrip(":/")
    if slug.endswith(".git"):
        slug = slug[:-4]
    base = f"https://raw.githubusercontent.com/{slug}/{sha}/bot/covers"
    urls = [f"{base}/slide_{i}.jpg" for i in range(len(images))]
    print(f"🖼️  Covers hosted at {base}")
    return urls

def _create_child_container(base, url, slide_no, total, attempts=4):
    """Create an IG carousel child container from a public image URL (with retries)."""
    last = None
    for a in range(attempts):
        r = requests.post(f"{base}/{IG_USER_ID}/media", data={
            "image_url":        url,
            "is_carousel_item": "true",
            "access_token":     IG_TOKEN,
        })
        data = r.json()
        if "id" in data:
            print(f"  Slide {slide_no}/{total} ✓")
            return data["id"]
        err = data.get("error", {})
        if _is_auth_error(err):
            raise SystemExit(
                "❌ Instagram token is invalid or expired: "
                f"{err.get('message')}\n"
                "→ Regenerate the token in Meta and update the GitHub secret "
                "INSTAGRAM_ACCESS_TOKEN.")
        last = err.get("error_user_msg") or err.get("message") or data
        print(f"  Slide {slide_no}/{total}: IG couldn't fetch yet ({last}) — retry {a + 1}/{attempts}")
        time.sleep(6)
    raise RuntimeError(f"Slide {slide_no}: Instagram could not fetch the cover ({last})")

def verify_token(base="https://graph.instagram.com/v21.0"):
    """Fail fast (before spending API calls) if the IG token is dead."""
    try:
        r = requests.get(f"{base}/{IG_USER_ID}",
                         params={"fields": "id,username", "access_token": IG_TOKEN}, timeout=15)
        data = r.json()
    except Exception as e:
        print(f"⚠️  Token pre-check skipped (network error: {e})")
        return
    if "error" in data:
        raise SystemExit(
            "❌ Instagram token check failed: "
            f"{data['error'].get('message')}\n"
            "→ Regenerate it with `python3 bot/get_token.py`, then update the "
            "GitHub secret INSTAGRAM_ACCESS_TOKEN (and INSTAGRAM_USER_ID if changed).")
    print(f"🔑 Instagram token OK — @{data.get('username', data.get('id'))}")

def post_to_instagram(images, caption):
    print("📱 Posting carousel to Instagram...")
    base = "https://graph.instagram.com/v21.0"

    # Host covers on GitHub's CDN, then create a child container from each URL
    urls = _host_covers_on_github(images)
    print("📦 Creating child containers...")
    total = len(urls)
    child_ids = [_create_child_container(base, url, i + 1, total)
                 for i, url in enumerate(urls)]

    # Create carousel container
    print("🎠 Creating carousel container...")
    r = requests.post(f"{base}/{IG_USER_ID}/media", data={
        "media_type":   "CAROUSEL",
        "children":     ",".join(child_ids),
        "caption":      caption,
        "access_token": IG_TOKEN,
    })
    carousel = r.json()
    print(f"Carousel: {carousel}")

    if "id" not in carousel:
        print(f"❌ Carousel creation failed: {carousel}")
        return None

    # Wait for Instagram to process media before publishing
    print("⏳ Waiting 30s for Instagram to process media...")
    time.sleep(30)

    # Publish
    r2 = requests.post(f"{base}/{IG_USER_ID}/media_publish", data={
        "creation_id":  carousel["id"],
        "access_token": IG_TOKEN,
    })
    result = r2.json()
    print(f"Published: {result}")
    return result.get("id")

# ── Step 6: Log to Notion ─────────────────────────────────────
def log_to_notion(content, post_id):
    if not (NOTION_TOKEN and NOTION_DB_ID):
        print("📝 Notion not configured — skipping log")
        return
    print("📝 Logging to Notion...")
    try:
        r = requests.post(
            "https://api.notion.com/v1/pages",
            headers={
                "Authorization":  f"Bearer {NOTION_TOKEN}",
                "Content-Type":   "application/json",
                "Notion-Version": "2022-06-28",
            },
            json={
                "parent": {"database_id": NOTION_DB_ID},
                "properties": {
                    "Name":        {"title":     [{"text": {"content": content["topic"]}}]},
                    "Status":      {"select":    {"name": "Scheduled" if post_id else "Error"}},
                    "Topic":       {"rich_text": [{"text": {"content": content["topic"]}}]},
                    "Caption":     {"rich_text": [{"text": {"content": content["caption"][:2000]}}]},
                    "Posted Date": {"date":      {"start": datetime.now().isoformat()}},
                },
            },
            timeout=15,
        )
        print(f"Notion: {r.status_code}")
        if r.status_code >= 300:
            # Not fatal — dedup no longer depends on Notion. Print body to debug schema.
            print(f"  Notion error body: {r.text[:300]}")
    except Exception as e:
        print(f"  Notion logging failed (non-fatal): {e}")

# ── Main ──────────────────────────────────────────────────────
def main():
    print("🚀 Swimnexar Instagram Bot starting...")

    if not os.environ.get("DRY_RUN"):
        verify_token()

    content   = generate_content()
    print(f"✅ Topic: {content['topic']}")

    waterpolo = _is_waterpolo(content["topic"])
    query     = content.get("pexels_query") or ("water polo" if waterpolo else "swimming")
    cover_img, photo_id = fetch_cover_photo(query, waterpolo, content["topic"])
    images    = create_carousel_images(content, cover_img)
    print(f"✅ Created {len(images)} slides")

    if os.environ.get("DRY_RUN"):
        print("🧪 DRY RUN — slides built, skipping Instagram publish & history update")
        print("🎉 Done (dry run)!")
        return

    post_id = post_to_instagram(images, content["caption"])
    if not post_id:
        log_to_notion(content, None)
        raise SystemExit("❌ Instagram publish failed — post was NOT created (see logs above)")

    print(f"✅ Posted! ID: {post_id}")
    _record_used_topic(content["topic"])
    _record_used_photo(photo_id)
    log_to_notion(content, post_id)
    print("🎉 Done!")

if __name__ == "__main__":
    main()
