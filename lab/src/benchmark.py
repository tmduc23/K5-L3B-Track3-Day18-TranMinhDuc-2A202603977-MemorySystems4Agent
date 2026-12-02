from __future__ import annotations

import json
import tempfile
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from agent_advanced import AdvancedAgent
from agent_baseline import BaselineAgent
from config import load_config

COLUMNS = (
    "Agent",
    "Agent tokens only",
    "Prompt tokens processed",
    "Cross-session recall",
    "Response quality",
    "Memory growth (bytes)",
    "Compactions",
)

# Câu trả lời dài hơn ngưỡng này bị coi là lan man (user trong dataset yêu cầu ngắn gọn).
CONCISE_CHAR_LIMIT = 300


@dataclass
class BenchmarkRow:
    agent_name: str
    agent_tokens_only: int
    prompt_tokens_processed: int
    recall_score: float
    response_quality: float
    memory_growth_bytes: int
    compactions: int


def _norm(text: str) -> str:
    return unicodedata.normalize("NFC", text or "").casefold()


def load_conversations(path: Path) -> list[dict[str, Any]]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _coverage(answer: str, expected: list[str]) -> float:
    if not expected:
        return 0.0
    normalized = _norm(answer)
    hits = sum(1 for item in expected if _norm(item) in normalized)
    return hits / len(expected)


def recall_points(answer: str, expected: list[str]) -> float:
    """1 nếu có đủ mọi chuỗi kỳ vọng, 0.5 nếu có một phần, 0 nếu không có (hoặc expected rỗng)."""

    coverage = _coverage(answer, expected)
    if coverage == 1.0:
        return 1.0
    if coverage > 0:
        return 0.5
    return 0.0


def heuristic_quality(answer: str, expected: list[str]) -> float:
    """Điểm chất lượng offline trong [0, 5] (KHÔNG phải đánh giá ngữ nghĩa của LLM thật):

    quality = 1 (có câu trả lời không rỗng)
            + 3 * tỉ lệ chuỗi kỳ vọng xuất hiện
            + 1 nếu câu trả lời gọn (<= 300 ký tự)
    Câu trả lời rỗng = 0.
    """

    if not (answer or "").strip():
        return 0.0
    score = 1.0 + 3.0 * _coverage(answer, expected)
    if len(answer.strip()) <= CONCISE_CHAR_LIMIT:
        score += 1.0
    return round(max(0.0, min(5.0, score)), 4)


def run_agent_benchmark(agent_name: str, agent, conversations: list[dict[str, Any]], config) -> BenchmarkRow:
    """Chạy một agent qua toàn bộ conversations theo giao thức thống nhất.

    - Mỗi conversation: nạp `turns` vào training thread riêng, ngay sau đó hỏi từng câu recall
      trong một thread mới riêng. Chỉ truyền `question` cho agent; `expected_contains` chỉ dùng
      để chấm.
    - Token/prompt/compaction cộng trên MỌI thread (training + recall).
    - Memory growth = tổng kích thước hồ sơ các user sau - trước.
    """

    users = list(dict.fromkeys(conv["user_id"] for conv in conversations))
    size_before = {user: agent.memory_file_size(user) for user in users}
    threads: list[str] = []
    recall_scores: list[float] = []
    quality_scores: list[float] = []

    for index, conv in enumerate(conversations):
        conv_id = str(conv.get("id") or f"conv-{index}")
        user_id = conv["user_id"]
        train_thread = f"{agent_name}::{conv_id}::train"
        threads.append(train_thread)
        for turn in conv["turns"]:
            agent.reply(user_id, train_thread, turn)

        for q_index, item in enumerate(conv.get("recall_questions", [])):
            recall_thread = f"{agent_name}::{conv_id}::recall::{q_index}"
            threads.append(recall_thread)
            result = agent.reply(user_id, recall_thread, item["question"])
            answer = str(result.get("response", "")) if isinstance(result, dict) else ""
            expected = list(item.get("expected_contains", []))
            recall_scores.append(recall_points(answer, expected))
            quality_scores.append(heuristic_quality(answer, expected))

    size_after = {user: agent.memory_file_size(user) for user in users}
    count = len(recall_scores)
    return BenchmarkRow(
        agent_name=agent_name,
        agent_tokens_only=sum(agent.token_usage(t) for t in threads),
        prompt_tokens_processed=sum(agent.prompt_token_usage(t) for t in threads),
        recall_score=round(sum(recall_scores) / count, 4) if count else 0.0,
        response_quality=round(sum(quality_scores) / count, 4) if count else 0.0,
        memory_growth_bytes=sum(size_after[u] for u in users) - sum(size_before[u] for u in users),
        compactions=sum(agent.compaction_count(t) for t in threads),
    )


def format_rows(rows: list[BenchmarkRow]) -> str:
    table = [
        [
            row.agent_name,
            row.agent_tokens_only,
            row.prompt_tokens_processed,
            f"{row.recall_score:.2f}",
            f"{row.response_quality:.2f}",
            row.memory_growth_bytes,
            row.compactions,
        ]
        for row in rows
    ]
    try:
        from tabulate import tabulate

        return tabulate(table, headers=COLUMNS, tablefmt="github", disable_numparse=True)
    except ImportError:  # pragma: no cover - tabulate nằm trong requirements
        lines = ["| " + " | ".join(COLUMNS) + " |", "|" + "---|" * len(COLUMNS)]
        lines += ["| " + " | ".join(str(c) for c in r) + " |" for r in table]
        return "\n".join(lines)


def _dataset_stats(conversations: list[dict[str, Any]]) -> str:
    turns = sum(len(c["turns"]) for c in conversations)
    questions = sum(len(c.get("recall_questions", [])) for c in conversations)
    return f"{len(conversations)} conversation · {turns} lượt · {questions} câu recall"


def run_suite(title: str, conversations: list[dict[str, Any]], config) -> list[BenchmarkRow]:
    """Mỗi suite: thư mục state tạm mới + agent mới -> không lệ thuộc lần chạy trước."""

    with tempfile.TemporaryDirectory(prefix="day18-bench-") as tmp:
        suite_config = replace(config, state_dir=Path(tmp))
        baseline = BaselineAgent(suite_config, force_offline=True)
        advanced = AdvancedAgent(suite_config, force_offline=True)
        rows = [
            run_agent_benchmark("Baseline", baseline, conversations, suite_config),
            run_agent_benchmark("Advanced", advanced, conversations, suite_config),
        ]
    print(f"## {title} ({_dataset_stats(conversations)})")
    print()
    print(format_rows(rows))
    print()
    return rows


def main() -> None:
    config = load_config(Path(__file__).resolve().parents[2])
    data_dir = config.base_dir / "lab" / "raw-data"
    standard = load_conversations(data_dir / "conversations.json")
    stress = load_conversations(data_dir / "advanced_long_context.json")

    print(
        f"Offline benchmark · compact threshold={config.compact_threshold_tokens} tokens, "
        f"keep={config.compact_keep_messages} messages"
    )
    print()
    run_suite("Standard benchmark", standard, config)
    run_suite("Long-Context Stress benchmark", stress, config)


if __name__ == "__main__":
    main()
