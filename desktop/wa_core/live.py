"""Live checking: pure logic (no OS calls, no Qt).

A port of extension/src/live_core.js with the same semantics; both pass desktop/tests/fixtures/live_cases.json.
One difference: offsets here are Python string indexes (code points), where the JS works in UTF-16 units.
Converting to UTF-16 for an OS text API is the caller's job (see utf16_offset).
"""
import json
import logging
import re
from collections import OrderedDict
from dataclasses import dataclass

from . import shared_data
from .errors import SignedOut

log = logging.getLogger(__name__)

ISSUE_TYPES = ("spelling", "grammar", "punctuation", "style")


def limits() -> dict:
    return shared_data.live()["limits"]


# JavaScript's \s, so trimming and splitting match the extension exactly.
_JS_SPACE = "\t\n\v\f\r              " \
            "    　﻿"
_JS_SPACE_RUN = re.compile(f"[{_JS_SPACE}]+")


def _js_trim(s: str) -> str:
    return s.strip(_JS_SPACE)


def utf16_offset(s: str, i: int) -> int:
    """UTF-16 units before code-point index i (what Windows text APIs count)."""
    return len(s[:i].encode("utf-16-le")) // 2


def utf16_to_index(s: str, units: int) -> int:
    """Inverse of utf16_offset (clamped; a unit inside a surrogate pair rounds down)."""
    n = 0
    for i, ch in enumerate(s):
        step = 2 if ord(ch) > 0xFFFF else 1
        if n + step > units:
            return i
        n += step
    return len(s)


# ---------------------------------------------------------------- blocks
_BREAKS = re.compile("[\r\n\u000b\u000c\u0085  ]+")
_SENTENCE_END = re.compile(f"[.!?…][\"')\\]]*[{_JS_SPACE}]+")


def skip_reason(text: str, lim: dict | None = None):
    lim = lim or limits()
    if len(text) < lim["min_block_chars"]:
        return "short"
    if len(_JS_SPACE_RUN.split(_js_trim(text))) < 2:
        return "short"
    if not any(ch.isalpha() for ch in text):
        return "no_letters"
    if "<block" in text or "</block" in text:
        return "markup"
    return None


@dataclass
class Block:
    start: int
    end: int
    text: str
    skip: str | None = None


def _block(start: int, text: str, force_skip=None) -> Block:
    return Block(start, start + len(text), text, force_skip or skip_reason(text))


def split_blocks(text: str, max_chars: int | None = None) -> list[Block]:
    """Split a field's text into paragraph blocks; long paragraphs become sentence chunks."""
    max_chars = max_chars or limits()["max_block_chars"]
    out: list[Block] = []
    lines = []
    pos = 0
    for m in _BREAKS.finditer(text):
        lines.append((pos, text[pos:m.start()]))
        pos = m.end()
    lines.append((pos, text[pos:]))
    for start, line in lines:
        if not _js_trim(line):
            continue
        if len(line) <= max_chars:
            out.append(_block(start, line))
            continue
        # Long paragraph: split at sentence ends and pack greedily.
        pieces = []
        frm = 0
        for m in _SENTENCE_END.finditer(line):
            pieces.append((frm, line[frm:m.end()]))
            frm = m.end()
        if frm < len(line):
            pieces.append((frm, line[frm:]))
        cur = None
        for off, piece in pieces:
            if len(piece) > max_chars:
                if cur:
                    out.append(_block(start + cur[0], cur[1]))
                    cur = None
                out.append(_block(start + off, piece, "too_long"))
                continue
            if cur and len(cur[1]) + len(piece) > max_chars:
                out.append(_block(start + cur[0], cur[1]))
                cur = None
            cur = (cur[0], cur[1] + piece) if cur else (off, piece)
        if cur:
            out.append(_block(start + cur[0], cur[1]))
    return out


# ---------------------------------------------------------------- span matching
_REMOVED = set("­​‌‍‎‏‪‫‬‭‮⁦⁧⁨⁩﻿")
_SPACES = set(_JS_SPACE) | set("     ")
_QUOTES = {"‘": "'", "’": "'", "‚": "'", "‛": "'",
           "“": '"', "”": '"', "„": '"', "‟": '"'}


def norm_map(s: str):
    """Normalized copy (no bidi/zero-width marks, single spaces, straight quotes) and a map from each
    normalized index to its raw index."""
    norm = []
    mapping = []
    prev_space = False
    for i, ch in enumerate(s):
        if ch in _REMOVED:
            continue
        if ch in _SPACES:
            if prev_space:
                continue
            norm.append(" ")
            mapping.append(i)
            prev_space = True
            continue
        prev_space = False
        norm.append(_QUOTES.get(ch, ch))
        mapping.append(i)
    return "".join(norm), mapping


def _is_word_char(ch) -> bool:
    if not ch:
        return False
    import unicodedata
    return ch.isalpha() or unicodedata.category(ch).startswith("N")


def _char_at(s: str, i: int):
    return s[i] if 0 <= i < len(s) else None


def _occurrences(hay: str, needle: str) -> list[int]:
    res = []
    if not needle:
        return res
    i = hay.find(needle)
    while i != -1:
        res.append(i)
        i = hay.find(needle, i + 1)
    return res


def _candidates(text: str, original: str) -> list[tuple[int, int]]:
    exact = [(s, s + len(original)) for s in _occurrences(text, original)]
    if exact:
        return exact
    t_norm, t_map = norm_map(text)
    o = norm_map(original)[0]
    if not o:
        return []
    found = _occurrences(t_norm, o)
    if not found:
        found = _occurrences(t_norm.lower(), o.lower())
    out = []
    for i in found:
        j = i + len(o) - 1
        if j < len(t_map):
            out.append((t_map[i], t_map[j] + 1))
    return out


def _common_suffix(a: str, b: str) -> int:
    n = 0
    while n < len(a) and n < len(b) and a[len(a) - 1 - n] == b[len(b) - 1 - n]:
        n += 1
    return n


def _overlaps(a, b) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def locate_issue(text: str, issue: dict, cursor: int = 0, taken=()):
    """Exact (start, end) of an issue in a block, or None.

    cursor: end of the previously located issue (reading-order tie-break). taken: (start, end) already used.
    """
    original = issue.get("original") or ""
    replacement = issue.get("replacement")
    if not original or original == replacement or len(original) > 120 or "\r" in original or "\n" in original:
        return None
    cands = _candidates(text, original)
    if not cands:
        return None
    if _is_word_char(original[0]) and _is_word_char(original[-1]):
        whole = [c for c in cands
                 if not _is_word_char(_char_at(text, c[0] - 1)) and not _is_word_char(_char_at(text, c[1]))]
        if whole:
            cands = whole
    before = norm_map(issue.get("before") or "")[0]

    def score(c):
        if not before:
            return 1 if _js_trim(text[:c[0]]) == "" else 0
        return _common_suffix(before, norm_map(text[:c[0]])[0])

    best, pick = -1, []
    for c in cands:
        s = score(c)
        if s > best:
            best, pick = s, [c]
        elif s == best:
            pick.append(c)
    chosen = next((c for c in pick if c[0] >= cursor), pick[0])
    if any(_overlaps(t, chosen) for t in taken):
        return None
    return chosen


def locate_all(text: str, issues: list, max_issues: int | None = None) -> list[dict]:
    """Locate one block's issues in reading order. Returns copies with start/end added, sorted by start."""
    max_issues = max_issues or limits()["max_issues_per_block"]
    out: list[dict] = []
    cursor = 0
    for issue in issues:
        if len(out) >= max_issues:
            break
        r = locate_issue(text, issue, cursor, [(o["start"], o["end"]) for o in out])
        if not r:
            continue
        out.append({**issue, "start": r[0], "end": r[1]})
        cursor = r[1]
    return sorted(out, key=lambda i: i["start"])


def carry_over(old_text: str, issues: list, new_text: str) -> list[dict]:
    """Keep the issues an edit from old_text to new_text didn't touch, shifted to their new position."""
    if old_text == new_text:
        return [dict(i) for i in issues]
    mx = min(len(old_text), len(new_text))
    p = 0
    while p < mx and old_text[p] == new_text[p]:
        p += 1
    s = 0
    while s < mx - p and old_text[len(old_text) - 1 - s] == new_text[len(new_text) - 1 - s]:
        s += 1
    delta = len(new_text) - len(old_text)
    out = []
    for i in issues:
        if i["end"] <= p:
            out.append(dict(i))
        elif i["start"] >= len(old_text) - s:
            out.append({**i, "start": i["start"] + delta, "end": i["end"] + delta})
    return out


# ---------------------------------------------------------------- cache, planning, rate limits
class LruCache:
    def __init__(self, max_items: int | None = None):
        self.max = max_items or limits()["cache_blocks"]
        self.map: OrderedDict = OrderedDict()

    def has(self, k) -> bool:
        return k in self.map

    __contains__ = has

    def get(self, k, default=None):
        if k not in self.map:
            return default
        self.map.move_to_end(k)
        return self.map[k]

    def set(self, k, v) -> None:
        self.map.pop(k, None)
        self.map[k] = v
        while len(self.map) > self.max:
            self.map.popitem(last=False)

    def __len__(self):
        return len(self.map)


def cache_key(cfg, text: str) -> str:
    return f"{getattr(cfg, 'explanation_language', 'auto') or 'auto'}|{0 if getattr(cfg, 'live_style', True) is False else 1}|{text}"


def plan_request(blocks, is_cached, lim: dict | None = None) -> list[dict]:
    """Pick the dirty blocks for one request, in document order, within the per-request caps."""
    lim = lim or limits()
    picked: list[dict] = []
    chars = 0
    for b in blocks:
        if b.skip or is_cached(b.text):
            continue
        if len(picked) >= lim["max_blocks_per_request"]:
            break
        if picked and chars + len(b.text) > lim["max_chars_per_request"]:
            break
        picked.append({"id": len(picked) + 1, "text": b.text})
        chars += len(b.text)
    return picked


class RateWindow:
    """At most `limit` events per sliding `window` seconds."""

    def __init__(self, limit: int, window: float = 60.0):
        self.limit = limit
        self.window = window
        self.times: list[float] = []

    def allow(self, now: float) -> bool:
        self.times = [t for t in self.times if now - t < self.window]
        if len(self.times) >= self.limit:
            return False
        self.times.append(now)
        return True

    def would_allow(self, now: float) -> bool:
        return sum(1 for t in self.times if now - t < self.window) < self.limit


# ---------------------------------------------------------------- the request
def build_system_prompt(cfg) -> str:
    data = shared_data.load()
    live = data["live"]
    langs = data["explanation_language"]
    lang = langs.get(cfg.explanation_language, langs["auto"])
    style = live["style_instruction"]["on" if cfg.live_style else "off"]
    return (live["system_prompt"]
            .replace("{style_instruction}", style)
            .replace("{explanation_language}", lang)
            .replace("{max_issues}", str(live["limits"]["max_issues_per_block"])))


def build_user_message(blocks: list[dict]) -> str:
    tpl = shared_data.live()["block_template"]
    return "\n".join(tpl.replace("{id}", str(b["id"])).replace("{text}", b["text"]) for b in blocks)


def build_live_request(blocks: list[dict], cfg) -> dict:
    """Messages API request for one live check. Always the fast model; never fallbacks, betas or temperature."""
    live = shared_data.live()
    model = cfg.fast_model
    req = dict(
        model=model,
        max_tokens=live["max_tokens"],
        system=build_system_prompt(cfg),
        messages=[{"role": "user", "content": build_user_message(blocks)}],
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": live["schema"]}},
    )
    if any(model.startswith(p) for p in live.get("disable_thinking_model_prefixes", [])):
        req["thinking"] = {"type": "disabled"}
    return req


def _valid_issue(i) -> bool:
    if not isinstance(i, dict):
        return False
    if not isinstance(i.get("block"), int) or isinstance(i.get("block"), bool):
        return False
    for k in ("before", "original", "replacement", "explanation"):
        if not isinstance(i.get(k), str):
            return False
    return bool(i["original"]) and i.get("type") in ISSUE_TYPES


def parse_live_response(raw) -> list[dict]:
    """The valid issues from the model's JSON (a str, or an already-parsed dict). Anything malformed gives []."""
    try:
        data = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
    except (TypeError, ValueError):
        log.info("live: response wasn't JSON")
        return []
    if not isinstance(data, dict) or not isinstance(data.get("issues"), list):
        return []
    keep = ("block", "before", "original", "replacement", "type", "explanation")
    return [{k: i[k] for k in keep} for i in data["issues"] if _valid_issue(i)]


def locate_results(blocks: list[dict], issues: list[dict], max_issues: int | None = None) -> dict:
    """Map each request block id to its located issues (block-relative offsets)."""
    out = {}
    for b in blocks:
        mine = [i for i in issues if i["block"] == b["id"]]
        out[b["id"]] = locate_all(b["text"], mine, max_issues)
    return out


def check_blocks(blocks: list[dict], cfg, account_client=None) -> list[dict]:
    """Send one live check (blocks = [{id, text}]) and return the valid issues. Raises WAError subclasses."""
    if not blocks:
        return []
    if not cfg.uses_account:
        from . import claude_client
        return claude_client.live_check(blocks, cfg)
    if account_client is None:
        raise SignedOut()
    return account_client.live_check(blocks, cfg)
