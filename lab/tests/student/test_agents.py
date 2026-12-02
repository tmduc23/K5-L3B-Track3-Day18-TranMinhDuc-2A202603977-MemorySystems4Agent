from __future__ import annotations

import unicodedata
from dataclasses import replace
from pathlib import Path

import pytest

from agent_advanced import AdvancedAgent
from agent_baseline import BaselineAgent
from config import load_config
from memory_store import CompactMemoryManager, UserProfileStore, estimate_tokens, extract_profile_updates

pytestmark = pytest.mark.cp5


def norm(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def make_config(tmp_path: Path):
    """Config cô lập cho từng test: state nằm trong tmp_path, ngưỡng compact nhỏ."""

    config = load_config(tmp_path)
    state_dir = tmp_path / "student-state"
    state_dir.mkdir(parents=True, exist_ok=True)
    return replace(config, state_dir=state_dir, compact_threshold_tokens=80, compact_keep_messages=2)


def test_user_markdown_read_write_edit(tmp_path: Path) -> None:
    store = UserProfileStore(make_config(tmp_path).state_dir / "profiles")

    # Chưa có file -> chuỗi rỗng, kích thước 0.
    assert store.read_text("minh_chau") == ""
    assert store.file_size("minh_chau") == 0

    path = store.write_text("minh_chau", "- location: Cần Thơ\n- note: Cần Thơ mùa nước nổi\n")
    assert path == store.path_for("minh_chau") and path.name == "User.md"
    assert path.resolve().is_relative_to(store.root_dir.resolve())

    # Edit chỉ thay lần xuất hiện đầu tiên.
    assert store.edit_text("minh_chau", "Cần Thơ", "Vũng Tàu") is True
    content = store.read_text("minh_chau")
    assert content == "- location: Vũng Tàu\n- note: Cần Thơ mùa nước nổi\n"
    assert store.edit_text("minh_chau", "Hải Phòng", "x") is False
    assert store.file_size("minh_chau") == len(content.encode("utf-8"))

    # Instance mới đọc lại đúng nội dung từ đĩa; user khác không bị ảnh hưởng.
    store.write_text("quoc_bao", "- location: Đà Lạt\n")
    reopened = UserProfileStore(store.root_dir)
    assert reopened.read_text("minh_chau") == content
    assert reopened.read_text("quoc_bao") == "- location: Đà Lạt\n"

    # ID khác nhau sau chuẩn hoá vẫn không dùng chung file; ID nguy hiểm không thoát root.
    assert store.path_for("a.b") != store.path_for("a_b")
    assert store.path_for("../../etc").resolve().is_relative_to(store.root_dir.resolve())

    # Correction qua upsert ghi đè fact cũ và giữ nguyên dòng ghi chú tự do.
    store.upsert_facts("minh_chau", {"location": "Quy Nhơn"})
    updated = store.read_text("minh_chau")
    assert "Quy Nhơn" in updated and "- location: Vũng Tàu" not in updated
    assert "- note: Cần Thơ mùa nước nổi" in updated
    assert store.facts("minh_chau")["location"] == "Quy Nhơn"


def test_compact_trigger(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    manager = CompactMemoryManager(config.compact_threshold_tokens, config.compact_keep_messages)
    manager.append("dài", "user", "Mình tên là Hoàng Yến. Mình đang sống ở Cần Thơ.")
    long_texts = [("Nhật ký pipeline dữ liệu và các bước kiểm thử. " * 10) + str(i) for i in range(8)]
    for text in long_texts:
        manager.append("dài", "user", text)

    ctx = manager.context("dài")
    assert manager.compaction_count("dài") >= 2
    assert ctx["compactions"] == manager.compaction_count("dài")
    # Recent giữ nguyên văn, đúng thứ tự.
    assert ctx["messages"] == [{"role": "user", "content": t} for t in long_texts[-2:]]
    # Summary còn fact từ message đầu tiên dù đã nén nhiều lần.
    summary = norm(ctx["summary"])
    assert "hoàng yến" in summary and "cần thơ" in summary
    # Summary ngắn hơn hẳn phần lịch sử đã thay thế -> context bị chặn.
    replaced = sum(estimate_tokens(t) for t in long_texts[:-2])
    assert estimate_tokens(ctx["summary"]) < replaced / 2
    # Thread khác không bị ảnh hưởng.
    manager.append("ngắn", "user", "Xin chào")
    assert manager.compaction_count("ngắn") == 0
    assert manager.context("ngắn")["summary"] == ""


def test_cross_session_recall(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    baseline = BaselineAgent(config, force_offline=True)
    advanced = AdvancedAgent(config, force_offline=True)
    lessons = [
        "Mình tên là Hoàng Yến. Mình đang sống ở Cần Thơ và làm data engineer.",
        "Mình không còn ở Cần Thơ nữa, giờ mình chuyển sang sống ở Quy Nhơn.",
        "Vũng Tàu chỉ là nơi đi họp, mình không sống ở đó.",
    ]
    for text in lessons:
        baseline.reply("yen", "học", text)
        advanced.reply("yen", "học", text)
    # Câu hỏi chứa địa danh cũ không được ghi đè hồ sơ.
    advanced.reply("yen", "hỏi", "Mình còn ở Cần Thơ không?")
    assert extract_profile_updates("Mình còn ở Cần Thơ không?") == {}

    # Baseline nhớ trong thread cũ nhưng quên ở thread mới.
    assert "hoàng yến" in norm(baseline.reply("yen", "học", "Mình tên gì?")["response"])
    fresh_baseline = norm(baseline.reply("yen", "mới", "Mình tên gì và đang ở đâu?")["response"])
    assert "hoàng yến" not in fresh_baseline and "quy nhơn" not in fresh_baseline

    # Advanced: instance mới, thread mới vẫn nhớ fact mới nhất, không nhắc fact cũ/nhiễu.
    restarted = AdvancedAgent(config, force_offline=True)
    answer = norm(restarted.reply("yen", "mới", "Mình tên gì, đang ở đâu và làm nghề gì?")["response"])
    assert "hoàng yến" in answer and "quy nhơn" in answer and "data engineer" in answer
    assert "cần thơ" not in answer and "vũng tàu" not in answer

    # User khác không thấy hồ sơ của "yen".
    other = norm(restarted.reply("khach", "mới", "Mình tên gì?")["response"])
    assert "hoàng yến" not in other
    assert restarted.memory_file_size("yen") > 0 and restarted.memory_file_size("khach") == 0


def test_compact_reduces_prompt_load_on_long_thread(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    baseline = BaselineAgent(config, force_offline=True)
    advanced = AdvancedAgent(config, force_offline=True)
    baseline_per_turn: list[int] = []
    advanced_per_turn: list[int] = []
    for i in range(30):
        text = ("Báo cáo vận hành mô hình và chi phí hạ tầng trong tuần. " * 8) + str(i)
        baseline_per_turn.append(baseline.reply("ops", "dài", text)["prompt_tokens"])
        advanced_per_turn.append(advanced.reply("ops", "dài", text)["prompt_tokens"])

    assert advanced.compaction_count("dài") > 0 and baseline.compaction_count("dài") == 0
    assert 0 < advanced.prompt_token_usage("dài") < baseline.prompt_token_usage("dài")
    # Tổng prompt bằng tổng từng lượt (không bỏ lượt, không đếm đôi).
    assert advanced.prompt_token_usage("dài") == sum(advanced_per_turn)
    assert baseline.prompt_token_usage("dài") == sum(baseline_per_turn)
    # Baseline tăng tuyến tính theo lịch sử; Advanced bị chặn sau khi compact.
    assert baseline_per_turn[-1] > 10 * baseline_per_turn[0]
    assert advanced_per_turn[-1] < 3 * advanced_per_turn[0]
    # Token hội thoại hai agent cùng bậc: chênh lệch nằm ở prompt, không phải ở message.
    assert abs(advanced.token_usage("dài") - baseline.token_usage("dài")) < baseline.token_usage("dài") * 0.2
