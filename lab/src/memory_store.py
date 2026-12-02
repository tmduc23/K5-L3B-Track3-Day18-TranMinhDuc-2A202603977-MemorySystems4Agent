from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from vi_text import find_known_locations, normalize_text, split_sentences

# Schema gợi ý (CHO SẴN): các field mà câu hỏi recall trong `lab/raw-data/` cần tới.
# Không bắt buộc lưu đúng dạng key-value này (lưu câu khẳng định nguyên văn rồi truy xuất
# theo từ khoá cũng được); tách fact thành field có cấu trúc là hướng bonus "Entity extraction".
PROFILE_FIELDS = {
    "name": "Tên",
    "location": "Nơi ở hiện tại",
    "profession": "Nghề nghiệp hiện tại",
    "response_style": "Style trả lời mong muốn",
    "interests": "Mối quan tâm kỹ thuật",
    "favorite_drink": "Đồ uống yêu thích",
    "favorite_food": "Món ăn yêu thích",
    "pet": "Thú cưng",
}

# Field có nhiều giá trị cộng dồn (union); các field còn lại: giá trị mới ghi đè giá trị cũ.
LIST_FIELDS = {"interests", "response_style"}


def _fold(text: str) -> str:
    """NFC + casefold để so khớp không phụ thuộc cách gõ / hoa thường."""

    return unicodedata.normalize("NFC", text or "").casefold()


def estimate_tokens(text: str) -> int:
    """Ước lượng token xác định: ~4 ký tự / token, 0 cho chuỗi rỗng, >= 1 cho chuỗi có nội dung."""

    stripped = (text or "").strip()
    if not stripped:
        return 0
    return max(1, math.ceil(len(stripped) / 4))


# ---------------------------------------------------------------------------
# Định dạng User.md
# ---------------------------------------------------------------------------

_PROFILE_LINE = re.compile(r"^- ([a-z_]+)(?: \([^)]*\))?: (.*)$")


def parse_profile_facts(markdown: str) -> dict[str, str]:
    """Đọc các dòng `- field (Nhãn): giá trị` trong User.md thành dict."""

    facts: dict[str, str] = {}
    for line in (markdown or "").splitlines():
        match = _PROFILE_LINE.match(line.strip())
        if match and match.group(1) in PROFILE_FIELDS:
            facts[match.group(1)] = match.group(2).strip()
    return facts


def _fact_line(key: str, value: str) -> str:
    return f"- {key} ({PROFILE_FIELDS[key]}): {value}"


def _split_items(value: str) -> list[str]:
    return [item.strip() for item in (value or "").split(",") if item.strip()]


def merge_profile_facts(old: dict[str, str], new: dict[str, str]) -> dict[str, str]:
    """Gộp fact mới vào hồ sơ: field đơn bị ghi đè (correction), field danh sách được hợp."""

    merged = dict(old)
    for key, value in new.items():
        if not value:
            continue
        if key in LIST_FIELDS and merged.get(key):
            items = _split_items(merged[key])
            for item in _split_items(value):
                if _fold(item) not in {_fold(x) for x in items}:
                    items.append(item)
            # "3 bullet" cụ thể hơn "bullet ngắn" -> bỏ bản chung chung.
            if any(re.match(r"\d+ bullet", x) for x in items):
                items = [x for x in items if x != "bullet ngắn"]
            merged[key] = ", ".join(items)
        else:
            merged[key] = value
    return merged


@dataclass
class UserProfileStore:
    """Persistent storage for `User.md`: mỗi user một file `<root_dir>/<slug>/User.md`."""

    root_dir: Path

    def path_for(self, user_id: str) -> Path:
        raw = unicodedata.normalize("NFC", str(user_id or "")).strip()
        if not raw:
            raise ValueError("user_id must not be empty")
        slug = re.sub(r"[^A-Za-z0-9_-]+", "_", raw).strip("_")
        if slug != raw:
            # ID đã bị chuẩn hoá -> thêm hash của ID gốc để hai user khác nhau không trùng file.
            digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]
            slug = f"{slug or 'user'}-{digest}"
        root = Path(self.root_dir).resolve()
        path = (root / slug / "User.md").resolve()
        if not path.is_relative_to(root):
            raise ValueError(f"unsafe user_id: {user_id!r}")
        return path

    def read_text(self, user_id: str) -> str:
        path = self.path_for(user_id)
        if not path.is_file():
            return ""
        return path.read_bytes().decode("utf-8")

    def write_text(self, user_id: str, content: str) -> Path:
        path = self.path_for(user_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        # write_bytes để Windows không đổi "\n" thành "\r\n" (giữ file_size chính xác).
        path.write_bytes(content.encode("utf-8"))
        return path

    def edit_text(self, user_id: str, search_text: str, replacement: str) -> bool:
        if not search_text:
            return False
        current = self.read_text(user_id)
        if search_text not in current:
            return False
        self.write_text(user_id, current.replace(search_text, replacement, 1))
        return True

    def file_size(self, user_id: str) -> int:
        path = self.path_for(user_id)
        return path.stat().st_size if path.is_file() else 0

    # Helper bổ sung ------------------------------------------------------

    def facts(self, user_id: str) -> dict[str, str]:
        return parse_profile_facts(self.read_text(user_id))

    def upsert_facts(self, user_id: str, updates: dict[str, str]) -> bool:
        """Ghi fact vào User.md; giữ nguyên các dòng không phải fact. Trả True nếu file đổi."""

        updates = {k: v for k, v in updates.items() if k in PROFILE_FIELDS and v}
        if not updates:
            return False
        current = self.read_text(user_id)
        merged = merge_profile_facts(parse_profile_facts(current), updates)
        lines = current.splitlines() if current.strip() else ["# User Profile", ""]
        written: set[str] = set()
        for index, line in enumerate(lines):
            match = _PROFILE_LINE.match(line.strip())
            if match and match.group(1) in merged:
                key = match.group(1)
                lines[index] = _fact_line(key, merged[key])
                written.add(key)
        for key in PROFILE_FIELDS:
            if key in merged and key not in written:
                lines.append(_fact_line(key, merged[key]))
        content = "\n".join(lines) + "\n"
        if content == current:
            return False
        self.write_text(user_id, content)
        return True


# ---------------------------------------------------------------------------
# Trích fact
# ---------------------------------------------------------------------------

# Dấu hiệu cho thấy địa danh / nghề KHÔNG phải fact hiện tại của người dùng.
_NOISE_MARKERS = (
    "không còn", "chứ không", "không phải", "không sống", "không làm", "không ở",
    "lúc đầu", "trước đó", "trước đây", "hồi trước", "mình nói", "đã nói", "từng",
    "đi họp", "ra họp", "nơi họp", "công tác", "du lịch", "đi chơi", "ghé",
    "đùa", "giả sử", "ví dụ", "đừng", "team", "đồng nghiệp", "công ty", "đối tác",
)
_RESIDENCE_BEFORE = re.compile(
    r"(?:\bở|sống ở|sống tại|chuyển (?:ra|vào|về|đến|tới|sang)|nơi ở(?: hiện tại)?(?: là|:)|quê ở)\s*$"
)
_VI_ROLES = (
    "kỹ sư phần mềm", "kỹ sư dữ liệu", "lập trình viên", "giáo viên", "giảng viên", "bác sĩ",
    "y tá", "kế toán", "luật sư", "nhà thiết kế", "sinh viên", "nghiên cứu sinh", "kiến trúc sư",
)
# Nghề phải đứng ngay sau "làm" / "là" / "sang" / "nghề": "đang làm backend engineer",
# "chuyển sang MLOps engineer", "nghề của mình vẫn là backend engineer".
_ROLE_PATTERN = re.compile(
    r"(?<!\w)(?:làm|là|sang|nghề)\s+("
    r"(?:[A-Za-z][A-Za-z0-9+/.-]*\s+){0,2}?"
    r"(?:engineer|developer|manager|scientist|designer|analyst|architect|researcher|consultant|tester)\b"
    r"|" + "|".join(_VI_ROLES) + r")",
    re.IGNORECASE,
)
_NAME_PATTERN = re.compile(
    r"(?:(?:mình|tôi|em)\s+tên\s+(?:là\s+)?|tên\s+(?:của\s+)?(?:mình|tôi|em)\s+(?:là\s+|:\s*)|^tên\s+(?:là\s+|:\s*))",
    re.IGNORECASE,
)
_INTEREST_KEYWORDS = (
    ("Python", r"python"), ("AI", r"ai"), ("MLOps", r"mlops"), ("RAG", r"rag"), ("LLM", r"llms?"),
    ("machine learning", r"machine learning"), ("data", r"data"), ("JavaScript", r"javascript"),
    ("TypeScript", r"typescript"), ("Rust", r"rust"), ("Go", r"golang"), ("Java", r"java"),
    ("DevOps", r"devops"), ("cloud", r"cloud"),
)
_STYLE_TRIGGER = re.compile(r"trả lời|giải thích|style|văn phong", re.IGNORECASE)


def _is_question(sentence: str) -> bool:
    return sentence.rstrip().endswith("?")


def _clauses(sentence: str) -> list[str]:
    parts = re.split(r"[,;:]|\s+nhưng\s+", sentence)
    return [p.strip() for p in parts if p.strip()]


def _extract_location(sentence: str) -> str | None:
    found: str | None = None
    for clause in _clauses(sentence):
        previous_end = 0
        for name, start in find_known_locations(clause):
            segment = _fold(clause[previous_end:start])
            clause_prefix = _fold(clause[:start])
            previous_end = start + len(name)
            if any(marker in segment for marker in _NOISE_MARKERS):
                continue
            if any(marker in clause_prefix for marker in ("đùa", "đi họp", "ra họp", "công tác", "du lịch")):
                continue
            if _RESIDENCE_BEFORE.search(segment):
                found = name
    return found


def _extract_profession(sentence: str) -> str | None:
    found: str | None = None
    for clause in _clauses(sentence):
        folded_clause = _fold(clause)
        if "đùa" in folded_clause:
            continue
        previous_end = 0
        for match in _ROLE_PATTERN.finditer(clause):
            segment = _fold(clause[previous_end:match.start(1)])
            previous_end = match.end(1)
            if any(marker in segment for marker in _NOISE_MARKERS):
                continue
            found = normalize_text(match.group(1))
    return found


def _extract_name(sentence: str) -> str | None:
    match = _NAME_PATTERN.search(sentence)
    if not match:
        return None
    words: list[str] = []
    for token in sentence[match.end():].split():
        cleaned = token.strip(",.!?;:\"'()")
        if not cleaned or not cleaned[0].isupper():
            break
        words.append(cleaned)
        if cleaned != token:  # gặp dấu câu -> hết tên
            break
    return " ".join(words) or None


def _extract_after(sentence: str, pattern: str) -> str | None:
    match = re.search(pattern + r"\s*([^,.!?;]+)", sentence, re.IGNORECASE)
    if not match:
        return None
    value = re.split(r"\s+(?:nhé|nha|đó|ạ)\b", match.group(1).strip())[0].strip()
    # "đồ uống yêu thích của mình là gì" là câu hỏi không có dấu "?" -> không phải fact.
    if not value or re.search(r"(?<!\w)(?:gì|đâu|nào|ai)(?!\w)", _fold(value)):
        return None
    return value


def _extract_style(sentence: str) -> list[str]:
    if not _STYLE_TRIGGER.search(sentence):
        return []
    folded = _fold(sentence)
    traits: list[str] = []
    if re.search(r"ngắn gọn|trả lời ngắn|câu trả lời (?:ngắn|gọn)|\bgọn\b", folded):
        traits.append("ngắn gọn")
    numbered = re.search(r"(\d+)\s*bullet", folded)
    if numbered:
        traits.append(f"{numbered.group(1)} bullet")
    elif "bullet" in folded:
        traits.append("bullet ngắn")
    if re.search(r"ví dụ (?:thực tế|thực chiến)", folded):
        traits.append("có ví dụ thực tế")
    if "trade-off" in folded:
        traits.append("nhấn trade-off")
    if "rõ ý" in folded:
        traits.append("rõ ý")
    if "có cấu trúc" in folded:
        traits.append("có cấu trúc")
    return traits


def _extract_interests(sentence: str) -> list[str]:
    folded = _fold(sentence)
    if not re.search(r"\bthích\b|quan tâm|đam mê|\bhọc\b", folded) or "không thích" in folded:
        return []
    found = []
    for label, pattern in _INTEREST_KEYWORDS:
        if re.search(rf"(?<![\w-]){pattern}(?![\w-])", folded):
            found.append(label)
    return found


def extract_profile_updates(message: str) -> dict[str, str]:
    """Chuyển lời người dùng thành fact ổn định theo `PROFILE_FIELDS`.

    - Bỏ câu hỏi (kết thúc bằng `?`) và câu điều kiện bắt đầu bằng "Nếu".
    - Correction: lấy giá trị KHÔNG đứng sau "không còn", "lúc đầu", "chứ không"...; giá trị
      mới hơn trong cùng message thắng giá trị cũ hơn.
    - Nhiễu: mệnh đề chứa "đùa", "đi họp", "công tác"... không cập nhật nơi ở/nghề.
    """

    updates: dict[str, str] = {}
    styles: list[str] = []
    interests: list[str] = []
    for sentence in split_sentences(message):
        if _is_question(sentence) or _fold(sentence).startswith("nếu"):
            continue
        name = _extract_name(sentence)
        if name:
            updates["name"] = name
        location = _extract_location(sentence)
        if location:
            updates["location"] = location
        profession = _extract_profession(sentence)
        if profession:
            updates["profession"] = profession
        drink = _extract_after(sentence, r"đồ uống (?:yêu thích|ưa thích|ruột)(?: của (?:mình|tôi))?(?: vẫn)? (?:là|:)")
        if drink:
            updates["favorite_drink"] = drink
        food = _extract_after(sentence, r"món(?: ăn)? (?:yêu thích|ưa thích|ruột)(?: của (?:mình|tôi))?(?: vẫn)? (?:là|:)")
        if food:
            updates["favorite_food"] = food
        if not re.search(r"không nuôi", _fold(sentence)):
            pet = _extract_after(sentence, r"(?:mình|tôi|em) (?:có )?nuôi (?:một |1 |hai |2 )?(?:bé |con |chú |em )?")
            if pet:
                updates["pet"] = pet
        styles += [s for s in _extract_style(sentence) if s not in styles]
        interests += [i for i in _extract_interests(sentence) if i not in interests]
    if styles:
        updates["response_style"] = ", ".join(styles)
    if interests:
        updates["interests"] = ", ".join(interests)
    return updates


# ---------------------------------------------------------------------------
# Trả lời recall từ fact (dùng chung cho Baseline - fact trong thread - và Advanced - User.md)
# ---------------------------------------------------------------------------

_FIELD_QUESTION_HINTS = {
    "name": (r"\btên\b", r"là ai"),
    "location": (r"ở đâu", r"nơi ở", r"đang sống", r"sống ở", r"còn ở", r"đang ở"),
    "profession": (r"nghề", r"làm gì", r"công việc"),
    "response_style": (r"style", r"kiểu trả lời", r"trả lời .*(?:thích|như thế nào)", r"văn phong"),
    "interests": (r"quan tâm", r"sở thích"),
    "favorite_drink": (r"đồ uống", r"uống gì"),
    "favorite_food": (r"món ăn", r"ăn gì"),
    "pet": (r"\bnuôi\b", r"thú cưng"),
}
_RECALL_HINT = re.compile(r"\?|nhắc lại|tóm tắt|nhớ lại|là gì", re.IGNORECASE)


def requested_fields(message: str) -> list[str]:
    """Các field mà message đang hỏi tới (rỗng nếu không phải câu hỏi/yêu cầu nhắc lại)."""

    if not _RECALL_HINT.search(message or ""):
        return []
    folded = _fold(message)
    return [key for key, hints in _FIELD_QUESTION_HINTS.items() if any(re.search(h, folded) for h in hints)]


def answer_from_facts(facts: dict[str, str], message: str, unknown_text: str) -> str:
    """Sinh câu trả lời xác định: chỉ nêu giá trị hiện tại của các field được hỏi."""

    fields = requested_fields(message)
    if not fields:
        return "Đã ghi nhận."
    lines = []
    missing = []
    for key in fields:
        if facts.get(key):
            lines.append(f"- {PROFILE_FIELDS[key]}: {facts[key]}")
        else:
            missing.append(PROFILE_FIELDS[key].lower())
    if missing:
        lines.append(f"- {unknown_text}: {', '.join(missing)}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Compact memory
# ---------------------------------------------------------------------------

_SNIPPET_CHARS = 60


def _parse_summary(summary: str) -> tuple[dict[str, str], list[str]]:
    facts: dict[str, str] = {}
    snippets: list[str] = []
    for line in (summary or "").splitlines():
        if line.startswith("Facts: "):
            for pair in line[len("Facts: "):].split("; "):
                key, _, value = pair.partition("=")
                if key in PROFILE_FIELDS and value:
                    facts[key] = value
        elif line.startswith("- "):
            snippets.append(line[2:])
    return facts, snippets


def summarize_messages(messages: list[dict[str, str]], max_items: int = 6) -> str:
    """Tóm tắt heuristic, có thể dùng lặp lại:

    - Message role `summary` (summary cũ) được parse lại -> kế thừa fact và trích đoạn cũ.
    - Fact ổn định từ message user được gộp bằng `merge_profile_facts` (correction ghi đè).
    - Giữ tối đa `max_items` trích đoạn ngắn (60 ký tự) của message user gần nhất.
    Độ dài summary bị chặn nên luôn ngắn hơn lịch sử dài mà nó thay thế.
    """

    facts: dict[str, str] = {}
    snippets: list[str] = []
    for message in messages:
        role = message.get("role", "")
        content = message.get("content", "") or ""
        if role == "summary":
            old_facts, old_snippets = _parse_summary(content)
            facts = merge_profile_facts(facts, old_facts)
            snippets.extend(old_snippets)
            continue
        if role != "user" or not content.strip():
            continue
        facts = merge_profile_facts(facts, extract_profile_updates(content))
        text = normalize_text(content)
        snippets.append(text if len(text) <= _SNIPPET_CHARS else text[:_SNIPPET_CHARS].rstrip() + "…")
    lines = []
    if facts:
        lines.append("Facts: " + "; ".join(f"{k}={facts[k]}" for k in PROFILE_FIELDS if k in facts))
    lines.extend(f"- {s}" for s in snippets[-max_items:] if max_items > 0)
    if not lines:
        lines.append(f"- (đã nén {len(messages)} message cũ)")
    return "\n".join(lines)


@dataclass
class CompactMemoryManager:
    """Giữ nguyên `keep_messages` message gần nhất; khi context vượt ngưỡng, phần cũ được
    gộp vào summary (kế thừa summary trước đó) và counter compaction tăng."""

    threshold_tokens: int
    keep_messages: int
    state: dict[str, dict[str, object]] = field(default_factory=dict)

    def _thread(self, thread_id: str) -> dict[str, object]:
        if thread_id not in self.state:
            self.state[thread_id] = {"messages": [], "summary": "", "compactions": 0}
        return self.state[thread_id]

    def context_tokens(self, thread_id: str) -> int:
        thread = self.state.get(thread_id)
        if not thread:
            return 0
        return estimate_tokens(str(thread["summary"])) + sum(
            estimate_tokens(m["content"]) for m in thread["messages"]  # type: ignore[union-attr]
        )

    def append(self, thread_id: str, role: str, content: str) -> None:
        thread = self._thread(thread_id)
        messages: list[dict[str, str]] = thread["messages"]  # type: ignore[assignment]
        messages.append({"role": role, "content": content})
        keep = max(0, self.keep_messages)
        if self.context_tokens(thread_id) > self.threshold_tokens and len(messages) > keep:
            old = messages[: len(messages) - keep]
            recent = messages[len(messages) - keep:]
            previous = [{"role": "summary", "content": str(thread["summary"])}] if thread["summary"] else []
            thread["summary"] = summarize_messages(previous + old)
            thread["messages"] = recent
            thread["compactions"] = int(thread["compactions"]) + 1

    def context(self, thread_id: str) -> dict[str, object]:
        thread = self.state.get(thread_id)
        if not thread:
            return {"messages": [], "summary": "", "compactions": 0}
        return {
            "messages": [dict(m) for m in thread["messages"]],  # type: ignore[union-attr]
            "summary": thread["summary"],
            "compactions": thread["compactions"],
        }

    def compaction_count(self, thread_id: str) -> int:
        thread = self.state.get(thread_id)
        return int(thread["compactions"]) if thread else 0
