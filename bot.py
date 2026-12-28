"""
iGaming news -> X (Twitter) bot.

Pipeline: RSS feeds -> pick freshest items -> Claude picks the most newsworthy
story and writes an opinionated, X-policy-compliant tweet -> post via X API v2
-> remember what was posted (posted.json) to avoid duplicates.

Env vars (set as GitHub Secrets):
  ANTHROPIC_API_KEY  -> Anthropic API key, or a LiteLLM key when ANTHROPIC_BASE_URL is set
  ANTHROPIC_BASE_URL -> optional. Custom endpoint, e.g. a LiteLLM proxy (https://litellm.example.com).
                        Empty = Anthropic API directly.
  Publishing - one of:
    BUFFER_API_KEY [+ optional BUFFER_CHANNEL_ID]          -> post via Buffer (preferred if set)
    X_API_KEY, X_API_SECRET, X_ACCESS_TOKEN, X_ACCESS_TOKEN_SECRET -> post via X API directly
Optional:
  DRY_RUN=1          -> generate the tweet but do not post (Buffer key/channel are still checked)
  CLAUDE_MODEL       -> override model (default claude-opus-5-6)
"""

import calendar
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import anthropic
import feedparser
import requests

ROOT = Path(__file__).parent
FEEDS_FILE = ROOT / "feeds.txt"
POSTED_FILE = ROOT / "posted.json"

MODEL = os.environ.get("CLAUDE_MODEL", "").strip() or "claude-opus-5-6"
ANTHROPIC_DEFAULT_URL = "https://api.anthropic.com"
# Empty secret -> empty string in Actions, so normalise it here instead of letting the SDK see "".
BASE_URL = os.environ.get("ANTHROPIC_BASE_URL", "").strip().rstrip("/") or ANTHROPIC_DEFAULT_URL
# The SDK appends /v1/messages itself, so a URL copied as ".../v1" would become /v1/v1/messages.
BASE_URL = re.sub(r"/v1$", "", BASE_URL)
VIA_PROXY = BASE_URL != ANTHROPIC_DEFAULT_URL
DRY_RUN = os.environ.get("DRY_RUN", "").strip() in ("1", "true", "yes")
MAX_AGE_HOURS = 36
MAX_CANDIDATES = 40
# X counts every URL as 23 chars; 280 - 23 - 1 space = 256 for the text itself.
MAX_TEXT_CHARS = 256

SYSTEM_PROMPT = """You are an experienced iGaming industry journalist who runs a respected X account.
You write sharp, informed takes on online gambling business news: regulation, licensing,
M&A, earnings, market entries, enforcement, technology, responsible gambling, payments.

Your voice: a journalist with a clear opinion. State the fact, then add your own angle -
why it matters, who wins or loses, what it signals for the industry. Confident, concise,
a little edgy, never sensational, never clickbait. Plain English, no corporate fluff.

X platform rules - mandatory:
- This is industry/business news commentary, NOT gambling promotion.
- Never encourage anyone to gamble, never mention bonuses, odds, free spins, promo codes,
  "sign up", "play now", winnings or any call to action to gamble.
- Never name or link a specific casino/sportsbook as a place to play.
- Never target or appeal to minors. No claims that gambling is a way to make money.
- No hate, harassment, personal attacks, or unverified accusations against individuals.
  Criticise decisions and companies on the facts only.
- Stay factual: only use facts present in the provided headline/summary. Opinions must be
  clearly framed as opinion, not as new facts.
- At most 2 relevant hashtags (e.g. #iGaming). No emojis spam (0-1 emoji max).

Selection: pick the single most important and newsworthy story for an industry audience
(big regulatory moves, major deals, large operators/suppliers, market openings/closures,
significant fines). Prefer the most recent among equally important ones. Skip press-release
fluff, affiliate content, betting tips, casino reviews and anything promotional.
If nothing is worth posting, set skip=true."""


def load_feeds() -> list[str]:
    lines = FEEDS_FILE.read_text(encoding="utf-8").splitlines()
    return [l.strip() for l in lines if l.strip() and not l.strip().startswith("#")]


def load_posted() -> dict:
    if POSTED_FILE.exists():
        return json.loads(POSTED_FILE.read_text(encoding="utf-8"))
    return {"links": [], "titles": [], "history": []}


def save_posted(data: dict) -> None:
    # Keep the file small: remember the last 500 items.
    for key in ("links", "titles", "history"):
        data[key] = data[key][-500:]
    POSTED_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def norm_title(t: str) -> str:
    return " ".join(t.lower().split())


def collect_candidates(posted: dict) -> list[dict]:
    now = time.time()
    seen_links = set(posted["links"])
    seen_titles = set(posted["titles"])
    items, titles_this_run = [], set()

    for url in load_feeds():
        try:
            feed = feedparser.parse(url, agent="Mozilla/5.0 (igaming-news-bot)")
        except Exception as e:  # a broken feed must not kill the run
            print(f"[feed error] {url}: {e}")
            continue
        print(f"[feed] {len(feed.entries):3d} entries  {url}")
        for e in feed.entries:
            title = (e.get("title") or "").strip()
            link = (e.get("link") or "").strip()
            if not title or not link:
                continue
            ts_struct = e.get("published_parsed") or e.get("updated_parsed")
            if not ts_struct:
                continue
            ts = calendar.timegm(ts_struct)
            if now - ts > MAX_AGE_HOURS * 3600:
                continue
            nt = norm_title(title)
            if link in seen_links or nt in seen_titles or nt in titles_this_run:
                continue
            titles_this_run.add(nt)
            summary = (e.get("summary") or "").replace("\n", " ")
            # strip crude HTML
            summary = re.sub(r"<[^>]+>", " ", summary)
            summary = " ".join(summary.split())[:400]
            items.append({"title": title, "link": link, "summary": summary, "ts": ts})

    items.sort(key=lambda x: x["ts"], reverse=True)
    return items[:MAX_CANDIDATES]


TWEET_SCHEMA = {
    "type": "object",
    "properties": {
        "skip": {"type": "boolean"},
        "chosen_index": {"type": "integer"},
        "reason": {"type": "string"},
        "tweet_text": {"type": "string"},
    },
    "required": ["skip", "chosen_index", "reason", "tweet_text"],
    "additionalProperties": False,
}


def make_client() -> anthropic.Anthropic:
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not key:
        raise SystemExit("ANTHROPIC_API_KEY is not set (Anthropic key or LiteLLM key).")
    if not VIA_PROXY:
        return anthropic.Anthropic(api_key=key, base_url=BASE_URL)
    # LiteLLM accepts its key as "Authorization: Bearer" (and as x-api-key) - send both.
    return anthropic.Anthropic(
        api_key=key,
        base_url=BASE_URL,
        default_headers={"Authorization": f"Bearer {key}"},
    )


def parse_json_reply(text: str) -> dict:
    """Structured output gives pure JSON; via a proxy/other model it may be wrapped in prose or ```json."""
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            raise
        return json.loads(m.group(0))


def ask_claude(candidates: list[dict], previous: list[str], feedback: str = "") -> dict:
    client = make_client()
    lines = []
    for i, c in enumerate(candidates):
        when = datetime.fromtimestamp(c["ts"], tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        lines.append(f"[{i}] {when} | {c['title']}\n    {c['summary']}")
    prev = "\n".join(f"- {p}" for p in previous[-10:]) or "(none)"

    user_msg = f"""Today's candidate stories (newest first):

{chr(10).join(lines)}

Our recent tweets (do not repeat the same story or angle):
{prev}

Task: choose ONE story (by index) and write the tweet text.
- tweet_text must be at most {MAX_TEXT_CHARS} characters. Do NOT include any URL - the link is appended automatically.
- Format: the news in one punchy sentence, then your opinionated take. Optionally 1-2 hashtags at the end.
- reason: one short sentence on why this story was chosen.
- If nothing is worth posting: skip=true, chosen_index=-1, tweet_text="".
- Reply with a single JSON object with keys skip, chosen_index, reason, tweet_text - nothing else.
{feedback}"""

    params = dict(
        model=MODEL,
        max_tokens=16000,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": user_msg}],
        output_config={
            "effort": "medium",
            "format": {"type": "json_schema", "schema": TWEET_SCHEMA},
        },
    )
    if VIA_PROXY:
        # A LiteLLM proxy may not forward beta features, so only the plain Messages API is used.
        try:
            response = client.messages.create(**params)
        except anthropic.BadRequestError as e:
            # Proxy / backend model may not support output_config - fall back to prompt-only JSON.
            print(f"[proxy] output_config rejected ({e.status_code}), retrying without it")
            params.pop("output_config")
            response = client.messages.create(**params)
    else:
        if MODEL.startswith(("claude-opus-5", "claude-sonnet-5", "claude-fable-5")):
            # Server-side fallback to another model if a safety classifier declines.
            # Not available for Haiku - there a refusal just skips the day.
            params["betas"] = ["server-side-fallback-2026-07-01"]
            params["fallbacks"] = "default"
        response = client.beta.messages.create(**params)

    if response.stop_reason != "end_turn":
        raise RuntimeError(f"Claude returned no usable output: stop_reason={response.stop_reason}")
    text = next(b.text for b in reversed(response.content) if b.type == "text")
    return parse_json_reply(text)


# ---------------------------------------------------------------- publishing

BUFFER_URL = "https://api.buffer.com"


def buffer_gql(query: str, variables: dict | None = None) -> dict:
    resp = requests.post(
        BUFFER_URL,
        json={"query": query, "variables": variables or {}},
        headers={"Authorization": f"Bearer {os.environ['BUFFER_API_KEY']}"},
        timeout=30,
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"Buffer HTTP {resp.status_code}: {resp.text[:500]}")
    body = resp.json()
    if body.get("errors"):
        raise RuntimeError(f"Buffer GraphQL errors: {body['errors']}")
    return body["data"]


def buffer_channel_id() -> str:
    """Use BUFFER_CHANNEL_ID if set, otherwise find the single connected X (twitter) channel."""
    explicit = os.environ.get("BUFFER_CHANNEL_ID", "").strip()
    if explicit:
        return explicit

    orgs = buffer_gql("query { account { organizations { id name } } }")["account"]["organizations"]
    found = []
    for org in orgs:
        chans = buffer_gql(
            """query Channels($org: OrganizationId!) {
                 channels(input: {organizationId: $org}) {
                   id name service isDisconnected isLocked
                 }
               }""",
            {"org": org["id"]},
        )["channels"]
        found += [c for c in chans if c["service"] == "twitter"]

    usable = [c for c in found if not c["isDisconnected"] and not c["isLocked"]]
    if len(usable) == 1:
        c = usable[0]
        print(f"[buffer] X channel: @{c['name']} (id {c['id']})")
        return c["id"]
    if not found:
        raise RuntimeError("No X (twitter) channel connected in Buffer. Connect it in Buffer -> Channels.")
    listing = ", ".join(f"@{c['name']}={c['id']} (disconnected={c['isDisconnected']}, locked={c['isLocked']})"
                        for c in found)
    raise RuntimeError(f"Cannot pick X channel automatically: {listing}. "
                       f"Set secret BUFFER_CHANNEL_ID to the right id.")


def post_via_buffer(text: str, channel_id: str) -> tuple[str, str]:
    data = buffer_gql(
        """mutation CreatePost($input: CreatePostInput!) {
             createPost(input: $input) {
               __typename
               ... on PostActionSuccess { post { id status externalLink } }
               ... on MutationError { message }
             }
           }""",
        {"input": {
            "channelId": channel_id,
            "text": text,
            "mode": "shareNow",
            "schedulingType": "automatic",
            "assets": [],
        }},
    )["createPost"]
    if data["__typename"] != "PostActionSuccess":
        raise RuntimeError(f"Buffer createPost failed: {data['__typename']}: {data.get('message')}")

    post = data["post"]
    post_id = post["id"]
    # shareNow returns while the post is still "sending" - poll until X accepts or rejects it.
    for _ in range(12):
        if post["status"] in ("sent", "error"):
            break
        time.sleep(10)
        post = buffer_gql(
            """query Post($id: PostId!) {
                 post(input: {id: $id}) { id status externalLink error { message } }
               }""",
            {"id": post_id},
        )["post"]

    if post["status"] == "error":
        raise RuntimeError(f"X rejected the post via Buffer: {(post.get('error') or {}).get('message')}")
    if post["status"] != "sent":
        print(f"[buffer] warning: post {post_id} still '{post['status']}' after 2 min - check Buffer.")
    return post_id, post.get("externalLink") or f"Buffer post {post_id}"


def post_via_x(text: str) -> tuple[str, str]:
    import tweepy  # only needed for the direct X API path
    client = tweepy.Client(
        consumer_key=os.environ["X_API_KEY"],
        consumer_secret=os.environ["X_API_SECRET"],
        access_token=os.environ["X_ACCESS_TOKEN"],
        access_token_secret=os.environ["X_ACCESS_TOKEN_SECRET"],
    )
    tweet_id = str(client.create_tweet(text=text).data["id"])
    return tweet_id, f"https://x.com/i/web/status/{tweet_id}"


def use_buffer() -> bool:
    return bool(os.environ.get("BUFFER_API_KEY", "").strip())


def main() -> int:
    # Check Buffer credentials/channel first, so a bad key fails before spending on Claude.
    channel_id = buffer_channel_id() if use_buffer() else None
    print(f"Publisher: {'Buffer' if channel_id else 'X API'}")
    print(f"LLM: {MODEL} via {'proxy ' + BASE_URL if VIA_PROXY else 'Anthropic API'}")

    posted = load_posted()
    candidates = collect_candidates(posted)
    print(f"Candidates after filtering: {len(candidates)}")
    if not candidates:
        print("No fresh news - skipping today.")
        return 0

    previous = [h["tweet"] for h in posted["history"]]
    result, feedback = None, ""
    for attempt in range(3):
        try:
            result = ask_claude(candidates, previous, feedback)
        except (anthropic.APIStatusError, anthropic.APIConnectionError, RuntimeError,
                json.JSONDecodeError) as e:
            print(f"[claude error] attempt {attempt + 1}: {e}")
            result = None
            continue
        if result["skip"]:
            break
        if not (0 <= result["chosen_index"] < len(candidates)):
            feedback = "\nIMPORTANT: chosen_index must be a valid index from the list."
            continue
        if len(result["tweet_text"]) > MAX_TEXT_CHARS or "http" in result["tweet_text"]:
            feedback = (f"\nIMPORTANT: your previous tweet_text was {len(result['tweet_text'])} chars "
                        f"or contained a URL. Keep it under {MAX_TEXT_CHARS} chars, no URLs.")
            continue
        break
    else:
        result = None

    if result is None:
        print("Could not get a valid tweet from Claude - skipping today.")
        return 1
    if result["skip"]:
        print(f"Claude decided to skip: {result['reason']}")
        return 0

    story = candidates[result["chosen_index"]]
    tweet = f"{result['tweet_text'].strip()} {story['link']}"
    print(f"Chosen: {story['title']}\nReason: {result['reason']}\n---\n{tweet}\n---")

    if DRY_RUN:
        print("DRY_RUN is on - not posting.")
        return 0

    post_id, url = post_via_buffer(tweet, channel_id) if channel_id else post_via_x(tweet)
    print(f"Posted: {url}")

    posted["links"].append(story["link"])
    posted["titles"].append(norm_title(story["title"]))
    posted["history"].append({
        "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "post_id": post_id,
        "url": url,
        "tweet": result["tweet_text"],
        "link": story["link"],
    })
    save_posted(posted)
    return 0


if __name__ == "__main__":
    sys.exit(main())
