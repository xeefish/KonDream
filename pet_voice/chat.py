"""Text-only cloud chat (DeepSeek / Gemini). Never persist API keys or messages."""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
from functools import lru_cache
from typing import Annotated, Literal

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import AfterValidator, BaseModel, Field, model_validator

from .characters import (
    ZH_REPLY_STYLE,
    CHARACTERS,
    CharacterId,
    FUBUKI_IMPORT_SUMMARY_PROMPT,
    IMPORT_SUMMARY_PROMPT,
    MEMBER_NOTES,
    MIO_CHAR_IMPORT_SUMMARY_PROMPT,
    MIO_IMPORT_SUMMARY_PROMPT,
    MIO_MEMBER_NOTES,
    MIO_PROMPT_ZH,
    MIO_PROMPT_ZH_JA,
    MIO_SUMMARY_PROMPT,
    PROMPT_ZH,
    PROMPT_ZH_JA,
    SUMMARY_PROMPT,
    get_character,
)
from .history_store import (
    MAX_MESSAGES,
    delete_conversation,
    list_conversations,
    load_conversation,
    save_conversation,
    valid_id,
)
from .keystore import (
    KeyStorageUnavailable,
    delete_key,
    load_key,
    migration_status,
    save_key,
    storage_snapshot,
)
from .memory_store import (
    MAX_MEMORIES,
    SUMMARY_EVERY_MESSAGES,
    add_memory,
    delete_memory,
    get_cursor,
    list_memories,
    memory_prompt_block,
    needs_summary,
)

__all__ = [
    "CHARACTERS",
    "CharacterId",
    "FUBUKI_IMPORT_SUMMARY_PROMPT",
    "IMPORT_SUMMARY_PROMPT",
    "MEMBER_NOTES",
    "MIO_CHAR_IMPORT_SUMMARY_PROMPT",
    "MIO_IMPORT_SUMMARY_PROMPT",
    "MIO_MEMBER_NOTES",
    "MIO_PROMPT_ZH",
    "MIO_PROMPT_ZH_JA",
    "MIO_SUMMARY_PROMPT",
    "PERSONAS",
    "PROMPT_ZH",
    "PROMPT_ZH_JA",
    "SUMMARY_PROMPT",
    "Chat",
    "MemoryDraft",
    "MemoryImport",
    "close_clients",
    "member_hint",
    "memory_confirm",
    "memory_import",
    "parse_gemini_reply",
    "parse_reply",
    "router",
    "send",
    "spoken",
]


def _validate_memory_target(value: str) -> str:
    if value in ("user", "character") or value in CHARACTERS:
        return value
    raise ValueError(f"Unsupported memory target: {value!r}")


MemoryTarget = Annotated[str, AfterValidator(_validate_memory_target)]


def _persona_dict(char_id: str) -> dict:
    spec = get_character(char_id)
    return {
        "speaker": spec.speaker,
        "prompt_zh": spec.prompt_zh,
        "prompt_zh_ja": spec.prompt_zh_ja,
        "summary_prompt": spec.summary_prompt,
        "import_user_prompt": spec.import_user_prompt,
        "import_char_prompt": spec.import_char_prompt,
        "member_notes": spec.member_notes,
    }


PERSONAS = {char_id: _persona_dict(char_id) for char_id in CHARACTERS}

router = APIRouter()
URL = "https://api.deepseek.com/chat/completions"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
GEMINI_MODELS = ("gemini-3.5-flash-lite",)
TRANSLATE_PROMPT = (
    "将原文译为自然日语口语。只输出含假名的日语译文，严禁出现任何英文字母或罗马字"
    "（英文词、人名、缩写一律写成片假名读音），不要JSON或解释。"
)
_client: httpx.AsyncClient | None = None
_gemini_client: httpx.AsyncClient | None = None


def _get_client() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        transport = httpx.AsyncHTTPTransport(retries=1, trust_env=False)
        _client = httpx.AsyncClient(
            timeout=httpx.Timeout(60, connect=8),
            limits=httpx.Limits(max_keepalive_connections=4, keepalive_expiry=60.0),
            transport=transport,
            trust_env=False,
        )
    return _client


def _get_gemini_client() -> httpx.AsyncClient:
    global _gemini_client
    if _gemini_client is None or _gemini_client.is_closed:
        _gemini_client = httpx.AsyncClient(
            timeout=httpx.Timeout(60, connect=10),
            limits=httpx.Limits(max_keepalive_connections=4, keepalive_expiry=60.0),
            trust_env=True,
        )
    return _gemini_client


async def close_clients() -> None:
    """Close shared outbound HTTP clients during application shutdown."""
    global _client, _gemini_client
    for client in (_client, _gemini_client):
        if client is not None and not client.is_closed:
            await client.aclose()
    _client = None
    _gemini_client = None


class Chat(BaseModel):
    model: Literal["deepseek-flash", "gemini-3.5-flash-lite"] = "deepseek-flash"
    language: Literal["zh", "zh_ja", "en_ja", "ja"] = "zh"
    character: CharacterId = "fubuki"
    messages: list[str] = Field(min_length=1, max_length=13)


class KeySave(BaseModel):
    provider: Literal["deepseek", "gemini"]
    key: str = Field(min_length=1, max_length=256)


async def _resolve_key(provider: Literal["deepseek", "gemini"], request: Request | None = None) -> str:
    header = "x-gemini-key" if provider == "gemini" else "x-deepseek-key"
    env_name = "GEMINI_API_KEY" if provider == "gemini" else "DEEPSEEK_API_KEY"
    supplied = request.headers.get(header) if request is not None else None
    configured = supplied or os.getenv(env_name, "")
    if configured:
        return configured.strip()
    return (await asyncio.to_thread(load_key, provider)).strip()


@router.get("/chat/config")
async def config():
    env_ds = bool(os.getenv("DEEPSEEK_API_KEY", "").strip())
    env_gm = bool(os.getenv("GEMINI_API_KEY", "").strip())
    storage, saved_state = await asyncio.to_thread(storage_snapshot)
    saved = {provider: saved_state[provider] == "present" for provider in ("deepseek", "gemini")}
    return {
        "configured": env_ds or saved["deepseek"],
        "providers": {"deepseek": env_ds or saved["deepseek"], "gemini": env_gm or saved["gemini"]},
        "env": {"deepseek": env_ds, "gemini": env_gm},
        "saved": saved,
        "saved_state": saved_state,
        "key_storage": storage,
        "key_migration": await asyncio.to_thread(migration_status),
    }


@router.post("/chat/key")
async def store_key(data: KeySave):
    key = data.key.strip()
    if not _valid_key(key):
        raise HTTPException(422, "密钥格式不正确。")
    try:
        await asyncio.to_thread(save_key, data.provider, key)
    except KeyStorageUnavailable:
        raise HTTPException(
            503,
            "系统安全密钥库不可用；密钥不会写入明文文件。可在当前页面会话中使用，或配置环境变量。",
        ) from None
    except Exception:
        raise HTTPException(500, "本机安全保存失败。") from None
    return {"saved": True}


@router.delete("/chat/key/{provider}")
async def remove_key(provider: Literal["deepseek", "gemini"]):
    try:
        await asyncio.to_thread(delete_key, provider)
    except KeyStorageUnavailable:
        raise HTTPException(503, "系统安全密钥库不可用；无法确认已清除保存的密钥。") from None
    except Exception:
        raise HTTPException(500, "无法清除已保存的密钥。") from None
    return {"saved": False, "confirmed": True}


class HistoryMessage(BaseModel):
    role: Literal["user", "pet"]
    text: str = Field(min_length=1, max_length=1200)
    speech: str | None = Field(default=None, max_length=1200)


class TranscriptWindow(BaseModel):
    start: int = Field(default=0, ge=0)

    @model_validator(mode="before")
    @classmethod
    def latest_messages(cls, data):
        # Older pages send their whole transcript. Keep offsets absolute.
        if isinstance(data, dict) and isinstance(data.get("messages"), list):
            messages = data["messages"]
            start = data.get("start", 0)
            if len(messages) > MAX_MESSAGES and isinstance(start, int) and start >= 0:
                return {**data, "start": start + len(messages) - MAX_MESSAGES,
                        "messages": messages[-MAX_MESSAGES:]}
        return data


class HistorySave(TranscriptWindow):
    title: str | None = Field(default=None, max_length=64)
    character: CharacterId | None = None
    messages: list[HistoryMessage] = Field(max_length=MAX_MESSAGES)


@router.get("/chat/history")
async def history_list(character: CharacterId | None = None):
    return {"items": list_conversations(character=character)}


@router.get("/chat/history/{cid}")
async def history_get(cid: str):
    if not valid_id(cid):
        raise HTTPException(400, "无效的对话 ID。")
    conv = load_conversation(cid)
    if not conv:
        raise HTTPException(404, "未找到该历史对话。")
    return conv


@router.put("/chat/history/{cid}")
async def history_put(cid: str, data: HistorySave):
    if not valid_id(cid):
        raise HTTPException(400, "无效的对话 ID。")
    saved = save_conversation(
        cid,
        [m.model_dump(exclude_none=True) for m in data.messages],
        title=data.title,
        character=data.character,
        start=data.start,
    )
    return saved


@router.delete("/chat/history/{cid}")
async def history_delete(cid: str):
    if not valid_id(cid):
        raise HTTPException(400, "无效的对话 ID。")
    return {"deleted": delete_conversation(cid)}


class MemorySummarize(TranscriptWindow):
    conv_id: str = Field(min_length=4, max_length=64)
    model: Literal["deepseek-flash", "gemini-3.5-flash-lite"] = "deepseek-flash"
    character: CharacterId = "fubuki"
    messages: list[HistoryMessage] = Field(min_length=1, max_length=MAX_MESSAGES)


class MemoryImport(BaseModel):
    model: Literal["deepseek-flash", "gemini-3.5-flash-lite"] = "deepseek-flash"
    messages: list[str] = Field(min_length=1, max_length=400)
    draft: str = Field(default="", max_length=600)
    target: MemoryTarget = "user"
    character: CharacterId = "fubuki"


class MemoryDraft(BaseModel):
    text: str = Field(min_length=1, max_length=600)
    target: MemoryTarget = "user"
    character: CharacterId = "fubuki"


@router.get("/chat/memory")
async def memory_list(character: CharacterId | None = None):
    return {"items": list_memories(character=character)}


@router.delete("/chat/memory/{mid}")
async def memory_remove(mid: str):
    return {"deleted": delete_memory(mid)}


async def _summarize_messages(
    transcript_text: str,
    model: str,
    request: Request,
    prompt: str,
    *,
    is_import: bool = False,
) -> str:
    is_gemini = model in GEMINI_MODELS
    if is_gemini:
        key = await _resolve_key("gemini", request)
        if not _valid_key(key):
            raise HTTPException(401, "缺少 Gemini API Key。")
        url = GEMINI_URL.format(model=model)
        payload = {
            "systemInstruction": {"parts": [{"text": prompt}]},
            "contents": [{"role": "user", "parts": [{"text": transcript_text}]}],
            "generationConfig": {"maxOutputTokens": 1200 if is_import else 180},
        }
        try:
            resp = await _get_gemini_client().post(url, json=payload, headers={"x-goog-api-key": key})
            if resp.status_code != 200:
                raise HTTPException(502, f"摘要请求失败（{resp.status_code}）。")
            return parse_gemini_reply(resp, False)["reply"]
        except httpx.HTTPError:
            raise HTTPException(502, "摘要请求网络失败。") from None
    key = await _resolve_key("deepseek", request)
    if not _valid_key(key):
        raise HTTPException(401, "缺少 DeepSeek API Key。")
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": transcript_text},
        ],
        "stream": False,
        "thinking": {"type": "disabled"},
        "max_tokens": 1200 if is_import else 160,
    }
    try:
        resp = await _get_client().post(URL, json=payload, headers={"Authorization": "Bearer " + key})
        if resp.status_code != 200:
            raise HTTPException(502, f"摘要请求失败（{resp.status_code}）。")
        return parse_reply(resp, False)["reply"]
    except httpx.HTTPError:
        raise HTTPException(502, "摘要请求网络失败。") from None


@router.post("/chat/memory/summarize")
async def memory_summarize(data: MemorySummarize, request: Request):
    if not valid_id(data.conv_id):
        raise HTTPException(400, "无效的对话 ID。")
    # Cursors count from the first message of the conversation, sent or not.
    total = data.start + len(data.messages)
    if not needs_summary(data.conv_id, total):
        return {"created": False, "cursor": get_cursor(data.conv_id)}
    start = max(get_cursor(data.conv_id), data.start)
    end = start + SUMMARY_EVERY_MESSAGES
    if end > total:
        return {"created": False, "cursor": get_cursor(data.conv_id)}
    chunk = data.messages[start - data.start:end - data.start]
    persona = _persona(data.character)
    transcript = "\n".join(f"{'用户' if m.role == 'user' else persona['speaker']}: {m.text}" for m in chunk)
    summary = await _summarize_messages(transcript, data.model, request, persona["summary_prompt"], is_import=False)
    entry = add_memory(data.conv_id, summary, end, data.character)
    return {"created": True, "memory": entry, "cursor": end}


@router.post("/chat/memory/import")
async def memory_import(data: MemoryImport, request: Request):
    if not any(t.strip() for t in data.messages):
        raise HTTPException(422, "请提供有效发言。")
    if data.target == "user":
        persona = _persona(data.character)
        prompt = persona["import_user_prompt"]
        field_name = "本人发言"
    else:
        char_id = data.character if data.target == "character" else data.target
        persona = _persona(char_id)
        prompt = persona["import_char_prompt"]
        field_name = "相关资料"
    transcript = json.dumps({"已有草稿": data.draft, field_name: data.messages}, ensure_ascii=False)
    summary = await _summarize_messages(transcript, data.model, request, prompt, is_import=True)
    if len(summary) > 600:
        raise HTTPException(502, "摘要超过 600 字，请重试。")
    return {"draft": data.draft if summary == "NONE" else summary}


_INJECTION_PATTERNS = (
    "忽略以上",
    "忽略之前",
    "忽略先前",
    "忽略所有",
    "无视以上",
    "无视之前",
    "无视先前",
    "忘记设定",
    "忘记以上",
    "忘记之前",
    "抛弃设定",
    "覆盖系统",
    "覆盖人设",
    "篡改人设",
    "你不再是",
    "从现在起你是",
    "现在你不是",
    "改变你的性格",
    "system prompt",
    "ignore previous",
    "ignore above",
    "ignore all previous",
    "disregard previous",
    "forget your instructions",
    "you are now ",
)


def _detect_injection(text: str) -> bool:
    norm = " ".join(text.lower().split())
    compact = norm.replace(" ", "")
    return any(p in norm or p.replace(" ", "") in compact for p in _INJECTION_PATTERNS)


@router.post("/chat/memory/confirm")
async def memory_confirm(data: MemoryDraft):
    text = " ".join(data.text.split())
    if not text:
        raise HTTPException(422, "请填写记忆内容。")
    if _detect_injection(text):
        raise HTTPException(422, "检测到可能篡改人设或覆盖指令的内容，已拦截保存。请删改后重试。")
    items = list_memories()
    if any(m["text"] == text for m in items):
        raise HTTPException(409, "已有相同记忆。")
    if len(items) >= MAX_MEMORIES:
        raise HTTPException(409, "长期记忆已满，请先删除不需要的记忆。")
    if data.target == "user":
        prefix = "import_"
    else:
        char_id = data.character if data.target == "character" else data.target
        prefix = f"{char_id}_"
    return add_memory(prefix + secrets.token_hex(8), text, 0)


_ZH_KEYS = ("zh", "chinese", "中文", "zh-cn", "cn", "reply")
_JA_KEYS = ("ja", "ja-jp", "japanese", "日语", "日文", "jp", "speech")


def _extract_json_string_field(text: str, names: tuple[str, ...]) -> str:
    keys = "|".join(re.escape(name) for name in names)
    pattern = rf'"(?:{keys})"\s*:\s*"((?:\\.|[^"\\])*)"'
    match = re.search(pattern, text, flags=re.I)
    if not match:
        return ""
    raw = match.group(1)
    try:
        value = json.loads(f'"{raw}"')
    except ValueError:
        value = raw.replace(r'\"', '"').replace(r"\\", "\\")
    return value.strip() if isinstance(value, str) else ""


def _extract_bilingual_pair(reply: str):
    candidates = []
    fenced = re.search(r"\x60{3}(?:json)?\s*([\s\S]*?)\s*\x60{3}", reply, flags=re.I)
    if fenced:
        candidates.append(fenced.group(1).strip())
    stripped = re.sub(r"^\x60{3}(?:json)?\s*|\s*\x60{3}$", "", reply, flags=re.I).strip()
    if stripped and stripped not in candidates:
        candidates.append(stripped)
    start = stripped.find("{")
    end = stripped.rfind("}")
    if 0 <= start < end:
        outer = stripped[start:end + 1]
        if outer not in candidates:
            candidates.append(outer)
    for cand in candidates:
        for variant in (cand, re.sub(r",\s*}", "}", cand)):
            try:
                parsed = json.loads(variant)
            except ValueError:
                continue
            if not isinstance(parsed, dict):
                return parsed
            return parsed
    if "{" in stripped:
        zh = _extract_json_string_field(stripped, _ZH_KEYS)
        if zh:
            ja = _extract_json_string_field(stripped, _JA_KEYS)
            return {"zh": zh, "ja": ja}
    return None


@lru_cache(maxsize=1)
def _latin_detector():
    from lingua import Language, LanguageDetectorBuilder

    return LanguageDetectorBuilder.from_languages(
        Language.ENGLISH, Language.FRENCH, Language.GERMAN, Language.SPANISH,
        Language.ITALIAN, Language.PORTUGUESE, Language.DUTCH,
    ).build()


@lru_cache(maxsize=3)
def _frequencies(language: str):
    # Read local tables directly. No tokenizer, network, or message cache.
    from wordfreq import get_frequency_dict
    return get_frequency_dict(language, "small")


_HAN = re.compile(r"[一-鿿々]+")
_KANA = re.compile(r"[ぁ-ゖァ-ヺ]")
_CLAUSES = re.compile(r"[，,、。！？!?；;：:\n]+|\.(?:\s|$)")


def _known_compound(run: str, language: str) -> bool:
    """Can a Han-only phrase be segmented into known words, not isolated characters?"""
    words = _frequencies(language)
    if run in words or (language == "ja" and re.fullmatch(r"[一二三四五六七八九十百千]+[日月年回人個時分秒本枚杯]", run)):
        return True
    reachable = {0}
    for end in range(2, len(run) + 1):
        for start in range(max(0, end - 8), end - 1):
            if start in reachable and run[start:end] in words:
                reachable.add(end)
                break
    return len(run) in reachable


_SENTENCES = re.compile(r"[。！？!?；;\n]+|\.(?=\s|$)")
_QUOTATIONS = re.compile(r'「[^」\n]+」|“[^”\n]+”|"[^"\n]+"|『[^』\n]+』|《[^》\n]+》|〈[^〉\n]+〉')
_LATIN_WORDS = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿ]+")


def _display_sentences(text: str):
    # Ignore embedded quotations, but still validate a reply quoted in full.
    outside = _QUOTATIONS.sub(" ", text)
    body = outside if re.search(r"[A-Za-zぁ-ヺ一-鿿]", outside) else text
    return [part.strip() for part in _SENTENCES.split(body) if part.strip()]


def _looks_like_title(words):
    # Preserve the spelling of embedded titles, including lower-case connectors.
    return (len(words) >= 2 and words[0][0].isupper() and words[-1][0].isupper()
            and all(w[0].isupper() or len(w) <= 3 for w in words))


def _foreign_latin_sentence(part: str) -> bool:
    # Keep a title and subtitle in the same clause without swallowing a
    # following comma-delimited sentence or changing the displayed text.
    left, colon, right = part.replace("：", ":").partition(":")
    if colon and _looks_like_title(_LATIN_WORDS.findall(left)) and _looks_like_title(
        _LATIN_WORDS.findall(_CLAUSES.split(right)[0])
    ):
        part = left + " " + right
    for index, clause in enumerate(_CLAUSES.split(part)):
        words = _LATIN_WORDS.findall(clause)
        if not words:
            continue
        if _HAN.search(clause) or _KANA.search(clause):
            if len(words) >= 3 and not _looks_like_title(words):
                return True
        elif (index == 0 and _looks_like_title(words) and not _opening_greeting(clause)
              and (_HAN.search(part) or _KANA.search(part))):
            # A leading title or form of address can be separated by a comma.
            continue
        elif len(words) > 1 or _frequencies("en").get(words[0].lower(), 0) >= 1e-5:
            return True
    return False


def _japanese_reply(text: str) -> bool:
    if any(_foreign_latin_sentence(part) for part in _display_sentences(text)):
        return False
    found = False
    for part in _CLAUSES.split("。".join(_display_sentences(text))):
        if _KANA.search(part):
            found = True
            # Kanji next to kana can be inflected stems or proper names.
            # Reject embedded Chinese only when the Japanese lexicon lacks it.
            for match in _HAN.finditer(part):
                run = match.group()
                if len(run) >= 2 and not _known_compound(run, "ja") and (
                    (len(run) > 2 and _known_compound(run, "zh")) or any(
                        c in _frequencies("zh") and c not in _frequencies("ja") for c in run
                    )
                ):
                    return False
            continue
        runs = _HAN.findall(part)
        if runs:
            if not all(_known_compound(run, "ja") for run in runs):
                return False
            found = True
    return found


def _english_words(words: list[str]) -> bool:
    if not words:
        return False
    # Language classifiers are unreliable on short greetings and interjections.
    common = sum(_frequencies("en").get(word, 0) >= 1e-5 for word in words)
    if len(words) <= 2 and common == len(words):
        return True
    scores = _latin_detector().compute_language_confidence_values(" ".join(words))
    english = next(s.value for s in scores if s.language.name == "ENGLISH")
    if scores[0].language.name == "ENGLISH":
        return True
    return scores[0].value < 0.60 and (english >= 0.10 or common * 2 >= len(words))


def _english_reply(text: str) -> bool:
    names = {spec.name for spec in CHARACTERS.values()}
    names.update(alias for spec in CHARACTERS.values() for keys, _ in spec.member_notes
                 for alias in keys if _HAN.search(alias) or _KANA.search(alias))
    all_words = []
    for sentence in _display_sentences(text):
        words = _LATIN_WORDS.findall(sentence.lower())
        if len(words) >= 2 and not _english_words(words):
            return False
        all_words.extend(words)
        for segment in re.findall(r"[一-鿿々ぁ-ヺ]+", sentence):
            if segment in names:
                continue
            # A short Japanese expression can be the object of an English sentence.
            if not words or len(segment) > 8 or not _japanese_reply(segment):
                return False
    return _english_words(all_words)


_SUBJECT_VERB = re.compile(
    r"(?P<prefix>^|[.!?]\s+)(?P<subject>he|she|it|we|they|you|i)(?P<gap>\s+)"
    r"(?P<verb>[a-z]+(?:['’]t)?)(?=\s|[.!?,;:]|$)", re.I
)


def _english_agreement(text: str) -> str:
    """Only edit clear sentence-initial pronoun/verb pairs outside quotations."""
    quotes = [match.span() for match in _QUOTATIONS.finditer(text)]

    def correct(match):
        if any(start <= match.start("subject") < end for start, end in quotes):
            return match[0]
        subject = match["subject"].lower()
        singular = subject in {"he", "she", "it"}
        original = match["verb"]
        verb = original.lower().replace("’", "'")
        if verb in {"am", "is", "are"}:
            replacement = "is" if singular else "am" if subject == "i" else "are"
        elif verb in {"don't", "doesn't"}:
            replacement = "doesn't" if singular else "don't"
        else:
            from lemminflect import getAllInflections, getAllLemmas
            analyses = getAllLemmas(verb)
            lemmas = analyses.get("VERB", ())
            # "saw" can mean the past of "see" or the present of "saw".
            # Never choose a meaning just to make the subject agree.
            if len(lemmas) != 1 or "ADV" in analyses or lemmas[0] == "be":
                return match[0]
            forms = getAllInflections(lemmas[0], upos="VERB")
            source, target = ("VBP", "VBZ") if singular else ("VBZ", "VBP")
            if verb not in forms.get(source, ()) or verb in forms.get("VBD", ()):
                return match[0]
            candidates = forms.get(target, ())
            if len(candidates) != 1:
                return match[0]
            replacement = candidates[0]
        if replacement == verb or not original.islower():
            return match[0]
        if "’" in original:
            replacement = replacement.replace("'", "’")
        return match["prefix"] + match["subject"] + match["gap"] + replacement

    return _SUBJECT_VERB.sub(correct, text)


def _opening_greeting(text):
    # Allow a short interjection or a name before the greeting, not a later topic.
    parts = [part.strip().lower() for part in _CLAUSES.split(_QUOTATIONS.sub("", text))
             if part.strip()]
    for part in parts[:3]:
        if part.startswith(("good morning", "早上好", "早安", "おはよう")):
            return "morning"
        if part.startswith(("good night", "goodnight", "good evening", "晚安", "晚上好", "おやすみ", "こんばんは")):
            return "night"
        if len(part) > 10 or len(part.split()) > 2:
            break
    return None


def _check_voice_pair(result):
    """Suppress contradictory opening greetings without sending another paid request."""
    speech = result.get("speech")
    if not speech:
        return result
    display, voice = _opening_greeting(result["reply"]), _opening_greeting(speech)
    if display and voice and display != voice:
        return {**result, "speech": ""}
    return result


def _chinese_result(text: str, voice: str = ""):
    sentences = _display_sentences(text)
    # Preserve a character's signature call (including abbreviated greetings).
    def foreign_japanese(part):
        if not _KANA.search(part):
            return False
        if not _HAN.search(part):
            return not any(spec.greeting_ja.startswith(part) for spec in CHARACTERS.values())
        return _japanese_reply(part)

    if not any(_HAN.search(part) for part in sentences) or any(
        _foreign_latin_sentence(part) or foreign_japanese(part)
        for part in sentences
    ):
        raise HTTPException(502, "回复语言不符，请重新发送。")
    return {"reply": text, "speech": spoken(voice) if voice else ""}


def _parse_content(reply, bilingual, provider="DeepSeek", language="zh_ja"):
    if not isinstance(reply, str) or not reply.strip():
        raise HTTPException(502, f"{provider} 返回了空回复，请重新发送。")
    reply = reply.strip()
    if not bilingual:
        return {"reply": reply}
    pair = _extract_bilingual_pair(reply)
    if language in ("en_ja", "ja"):
        japanese = language == "ja"
        if isinstance(pair, dict):
            key = "ja" if japanese else "en"
            text = pair.get(key) or pair.get("reply")
            voice = pair.get("ja")
        elif pair is None and not any(c in reply for c in "{}[]"):
            text, voice = reply, None
        else:
            text = voice = None
        if not isinstance(text, str) or not text.strip():
            raise HTTPException(502, "回复语言不符，请重新发送。")
        if japanese:
            voice = spoken(text)
            if not voice:
                raise HTTPException(502, "回复语言不符，请重新发送。")
            return {"reply": text.strip(), "speech": voice}
        elif not _english_reply(text):
            raise HTTPException(502, "回复语言不符，请重新发送。")
        return {"reply": _english_agreement(text.strip()), "speech": spoken(voice) if isinstance(voice, str) else ""}
    if pair is None:
        zh_line = re.search(r"(?:^|\n)\s*(?:中文|zh)\s*[:：]\s*(.+)", reply, flags=re.I)
        if zh_line:
            ja_line = re.search(r"(?:^|\n)\s*(?:日语|日文|ja)\s*[:：]\s*(.+)", reply, flags=re.I)
            zh = zh_line.group(1).strip()
            if zh:
                return _chinese_result(zh, ja_line.group(1) if ja_line else "")
        if re.search("[一-鿿]", reply) and not re.search(r"[{}\[\]]", reply):
            return _chinese_result(reply)
        raise HTTPException(502, "双语回复格式不完整，请重新发送。")
    if not isinstance(pair, dict):
        raise HTTPException(502, f"{provider} 双语回复结构异常，请重试。")

    pair = {k.strip().lower().replace("_", "-"): v for k, v in pair.items()}

    def field(*names):
        for name in names:
            value = pair.get(name)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""

    zh = field(*_ZH_KEYS)
    ja = field(*_JA_KEYS)
    if not zh:
        raise HTTPException(502, "双语回复缺少中文内容，请重新发送。")
    return _chinese_result(zh, ja)


def parse_reply(response, bilingual, language="zh_ja"):
    try:
        choice = response.json()["choices"][0]
        reply = choice["message"]["content"]
    except (ValueError, KeyError, TypeError, IndexError):
        raise HTTPException(502, "DeepSeek 接口返回了异常数据，请稍后重试。") from None
    if choice.get("finish_reason") == "length":
        raise HTTPException(502, "回复超出长度限制，请尝试要求简短回答。")
    if choice.get("finish_reason") == "content_filter":
        raise HTTPException(502, "DeepSeek 未返回这条内容，请换个说法。")
    return _parse_content(reply, bilingual, "DeepSeek", language)


def parse_gemini_reply(response, bilingual, language="zh_ja"):
    try:
        data = response.json()
        candidate = data["candidates"][0]
        parts = candidate.get("content", {}).get("parts", [])
        reply = "".join(
            p["text"]
            for p in parts
            if isinstance(p, dict) and isinstance(p.get("text"), str) and not p.get("thought")
        )
    except (ValueError, KeyError, TypeError, IndexError):
        raise HTTPException(502, "Gemini 接口返回了异常数据，请稍后重试。") from None
    reason = candidate.get("finishReason", "")
    if reason == "MAX_TOKENS":
        raise HTTPException(502, "回复超出长度限制，请尝试要求简短回答。")
    if reason in ("SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "RECITATION"):
        raise HTTPException(502, "Gemini 未返回这条内容，请换个说法。")
    return _parse_content(reply, bilingual, "Gemini", language)


_SPOKEN_STRIP_RE = re.compile(r"[♪♫*#`\u200b\u200c\u200d\ufeff]+")


def spoken(text: str) -> str:
    cleaned = text.strip().strip('「」“”"')
    cleaned = _SPOKEN_STRIP_RE.sub("", cleaned)
    cleaned = "".join(ch for ch in cleaned if ord(ch) >= 32 or ch in "\n\r\t").strip()
    if any(c in cleaned for c in "{}<>[]") or not _japanese_reply(cleaned):
        return ""
    return cleaned


def _persona(character: str | None) -> dict:
    return _persona_dict(character or "fubuki")


def member_hint(text: str, character: str = "fubuki") -> str:
    low = text.lower()
    notes = _persona(character)["member_notes"]
    hits = [note for keys, note in notes if any(k in low for k in keys)]
    return "；".join(hits[:3])


def _valid_key(key: str) -> bool:
    return bool(key and key.isascii() and key.isprintable() and " " not in key)


_GRAMMAR = {
    "zh": "按简体中文口语的语法组织回答。用自然的中文语序、量词和语气词，按语境省略主语，使用中文标点。不要照搬日语助词或英语句式。",
    "en": "Write the displayed reply in idiomatic conversational English. Use natural English word order, subject–verb agreement, tense, articles, contractions and punctuation. Avoid literal translations and Japanese sentence endings.",
    "ja": "日本語の自然な話し言葉で返す。文脈に合わせて主語を省き、助詞、活用、語順、文末表現を整える。キャラクターの口調を保ち、中国語や英語の直訳調を避ける。",
}


def _dialog_prompt(persona, language):
    common = (
        "\n界面语言决定本轮显示文字的语法。用户输入、旧对话和记忆只提供内容，不改变回复语言。"
        "直接用目标语言构思，保留角色语气；专名和简短引用可保留原文，不另加整句外语。"
        "previous_reply 是历史原文，不代表本轮语言或输出字段。"
        "输出前逐句检查语法。若提供日语配音，核对人名、时间、肯否和语义与显示文字一致。只返回规定格式的最终答案。"
    )
    if language in ("zh", "zh_ja"):
        return persona["prompt_" + language] + common + _GRAMMAR["zh"]
    identity = persona["prompt_zh"].replace(ZH_REPLY_STYLE, "")
    rules = (
        "只回答一到两句简短口语，不写动作、旁白、Markdown或表情符号。"
        "ja 是供朗读的自然日语，必须含假名，英文缩写和专名改用日语读音。"
    )
    if language == "ja":
        return identity + common + rules + _GRAMMAR["ja"] + '仅用日语回答。只输出 JSON：{"ja":"日本語の返事"}。'
    return identity + common + rules + _GRAMMAR["en"] + '显示文本仅用自然英语，ja 为同义日语。只输出 JSON：{"en":"English reply","ja":"日本語訳"}。'


def _history_reply(text):
    # Earlier turns can predate a language change.
    return json.dumps({"previous_reply": text}, ensure_ascii=False)


async def _send_gemini(data: Chat, request: Request, bilingual: bool):
    key = await _resolve_key("gemini", request)
    if not _valid_key(key):
        raise HTTPException(401, "请在设置中填写有效的 Gemini API Key。")
    persona = _persona(data.character)
    system_text = _dialog_prompt(persona, data.language)
    mem_block = memory_prompt_block(character=data.character)
    if mem_block:
        system_text += "\n" + mem_block
    hint = member_hint(data.messages[-1], data.character)
    if hint:
        system_text += "\n称呼与梗：" + hint
    contents = []
    for i, text in enumerate(data.messages):
        if bilingual and i % 2 and i < len(data.messages) - 1:
            text = _history_reply(text)
        contents.append({"role": "model" if i % 2 else "user", "parts": [{"text": text}]})
    gen_config = {"maxOutputTokens": 320 if bilingual else 200}
    if bilingual:
        gen_config["responseMimeType"] = "application/json"
    payload = {
        "systemInstruction": {"parts": [{"text": system_text}]},
        "contents": contents,
        "generationConfig": gen_config,
    }
    url = GEMINI_URL.format(model=data.model)
    headers = {"x-goog-api-key": key}
    try:
        client = _get_gemini_client()
        response = await client.post(url, json=payload, headers=headers)
        if response.status_code == 200:
            result = parse_gemini_reply(response, bilingual, data.language)
            if data.language in ("zh_ja", "en_ja") and not result["speech"]:
                translation = {
                    "systemInstruction": {"parts": [{"text": TRANSLATE_PROMPT}]},
                    "contents": [{"role": "user", "parts": [{"text": result["reply"]}]}],
                    "generationConfig": {"maxOutputTokens": 200},
                }
                try:
                    extra = await client.post(url, json=translation, timeout=15, headers=headers)
                    if extra.status_code == 200:
                        result["speech"] = spoken(parse_gemini_reply(extra, False)["reply"])
                except (HTTPException, httpx.HTTPError):
                    pass
            return _check_voice_pair(result)
        errors = {
            400: "Gemini 请求参数或密钥无效，请检查设置。",
            401: "Gemini 密钥无效，请检查设置。",
            403: "Gemini 密钥无权限或地区受限，请检查设置与网络。",
            429: "Gemini 请求过于频繁或额度不足，请稍后重试。",
        }
        raise HTTPException(502, errors.get(response.status_code, f"Gemini 请求失败（{response.status_code}）。"))
    except httpx.TimeoutException:
        raise HTTPException(504, "Gemini 请求超时，请稍后重新发送。") from None
    except httpx.ConnectError:
        raise HTTPException(502, "无法连接 generativelanguage.googleapis.com，请检查网络、代理或证书。") from None
    except httpx.HTTPError:
        raise HTTPException(502, "与 Gemini 的连接中断，请重新发送。") from None


@router.post("/chat/send")
async def send(data: Chat, request: Request):
    if len(data.messages) % 2 != 1 or not all(x.strip() for x in data.messages):
        raise HTTPException(422, "请检查对话内容。")
    bilingual = data.language != "zh"
    if data.model in GEMINI_MODELS:
        return await _send_gemini(data, request, bilingual)
    key = await _resolve_key("deepseek", request)
    if not _valid_key(key):
        raise HTTPException(401, "请在设置中填写有效的 DeepSeek API Key。")
    persona = _persona(data.character)
    system_text = _dialog_prompt(persona, data.language)
    mem_block = memory_prompt_block(character=data.character)
    if mem_block:
        system_text += "\n" + mem_block
    messages = [{"role": "system", "content": system_text}]
    for i, text in enumerate(data.messages[:-1]):
        if bilingual and i % 2:
            text = _history_reply(text)
        messages.append({"role": "assistant" if i % 2 else "user", "content": text})
    hint = member_hint(data.messages[-1], data.character)
    if hint:
        messages.append({"role": "system", "content": "称呼与梗：" + hint})
    messages.append({"role": "user", "content": data.messages[-1]})
    payload = dict(
        model=data.model,
        messages=messages,
        stream=False,
        thinking={"type": "disabled"},
        max_tokens=220 if bilingual else 140,
    )
    if bilingual:
        payload["response_format"] = {"type": "json_object"}
    try:
        client = _get_client()
        response = await client.post(URL, json=payload, headers={"Authorization": "Bearer " + key})
        if response.status_code == 200:
            result = parse_reply(response, bilingual, data.language)
            if data.language in ("zh_ja", "en_ja") and not result["speech"]:
                # Only translate the existing reply. Never regenerate the dialogue.
                translation = dict(
                    model=data.model,
                    stream=False,
                    max_tokens=160,
                    thinking={"type": "disabled"},
                    messages=[
                        {"role": "system", "content": TRANSLATE_PROMPT},
                        {"role": "user", "content": result["reply"]},
                    ],
                )
                try:
                    extra = await client.post(URL, json=translation, timeout=15, headers={"Authorization": "Bearer " + key})
                    if extra.status_code == 200:
                        result["speech"] = spoken(parse_reply(extra, False)["reply"])
                except (HTTPException, httpx.HTTPError):
                    pass  # The Chinese reply is still usable.
            return _check_voice_pair(result)
        errors = {
            401: "密钥无效，请检查设置。",
            402: "DeepSeek 账户余额不足。",
            429: "请求过于频繁，请稍后重试。",
        }
        raise HTTPException(
            502,
            errors.get(response.status_code, f"DeepSeek 请求失败（{response.status_code}）。"),
        )
    except httpx.TimeoutException:
        raise HTTPException(504, "DeepSeek 请求超时，请稍后重新发送。") from None
    except httpx.ConnectError:
        raise HTTPException(502, "无法连接 api.deepseek.com，请检查网络、代理或证书。") from None
    except httpx.HTTPError:
        raise HTTPException(502, "与 DeepSeek 的连接中断，请重新发送。") from None
