# Báo cáo cá nhân — Day18 Track3: Memory Systems for AI Agent

## Thông tin và cách tái hiện

- Họ và tên: Trần Minh Đức
- MSSV: 2A202603977
- Link repo và commit code đã chạy: https://github.com/tmduc23/K5-L3B-Track3-Day18-TranMinhDuc-2A202603977-MemorySystems4Agent · commit `aa39009` (code + log trong `lab/results/`)
- Môi trường: Windows 11, Python 3.12.10, venv `.venv` chỉ cài bộ offline (`pytest 8.4.2`, `python-dotenv 1.0.1`, `tabulate 0.9.0`).

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r lab/config/requirements.txt
python lab/tools/check_frozen.py                 # FROZEN OK: 39/39
python lab/tools/test_lab.py -q                  # 51 passed
python lab/src/benchmark.py                      # chạy 2 lần, output giống hệt
```

## Thiết kế CP1–CP3

**Ba lớp nhớ, mỗi lớp một nhiệm vụ:**

| Lớp | Nơi lưu | Sống bao lâu | Dùng ở đâu |
|---|---|---|---|
| Short-term (recent messages) | `CompactMemoryManager.state[key]["messages"]` (RAM) | trong một thread | cả Baseline (toàn bộ lịch sử) và Advanced (chỉ `keep_messages` gần nhất) |
| Compact summary | `state[key]["summary"]` (RAM) | trong một thread | chỉ Advanced, thay cho phần lịch sử cũ |
| Persistent profile | `state/profiles/<user>/User.md` (đĩa) | qua thread và qua instance mới | chỉ Advanced |

**Estimator** (`memory_store.estimate_tokens`): `ceil(len(text.strip()) / 4)`, chuỗi rỗng = 0, có nội dung ≥ 1. Cả hai agent và benchmark dùng chung hàm này.

**Định dạng `User.md`** — field có cấu trúc theo `PROFILE_FIELDS`, mỗi fact một dòng:

```markdown
# User Profile

- name (Tên): DũngCT
- location (Nơi ở hiện tại): Huế
- profession (Nghề nghiệp hiện tại): MLOps engineer
- interests (Mối quan tâm kỹ thuật): Python, AI, RAG
- favorite_drink (Đồ uống yêu thích): cà phê sữa đá
- response_style (Style trả lời mong muốn): ngắn gọn, có ví dụ thực tế, rõ ý, bullet ngắn, nhấn trade-off, có cấu trúc
- favorite_food (Món ăn yêu thích): mì Quảng
- pet (Thú cưng): corgi tên Bơ
```

(Đây là hồ sơ thật sau suite Standard.) `UserProfileStore.upsert_facts` chỉ thay dòng của field liên quan và giữ nguyên các dòng tự do khác. Field đơn (tên, nơi ở, nghề, đồ uống...) bị **ghi đè** → correction tự động thay fact cũ; `interests` và `response_style` được **hợp** (union) vì người dùng bổ sung dần (`merge_profile_facts`).

**Trích fact** (`extract_profile_updates`), xử lý theo từng câu (`split_sentences`) và từng mệnh đề (tách theo `,`, `;`, `:`, "nhưng"):
- Bỏ câu kết thúc bằng `?` và câu điều kiện bắt đầu bằng "Nếu".
- Nơi ở: địa danh từ `find_known_locations` chỉ được nhận khi đoạn ngay trước nó kết thúc bằng dấu hiệu cư trú (`ở`, `sống ở`, `chuyển sang sống ở`, `nơi ở hiện tại là`...) **và** đoạn đó không chứa dấu hiệu phủ định/nhiễu (`không còn`, `chứ không`, `lúc đầu`, `trước đó`, `đi họp`, `công tác`, `đùa`, `team`, `đối tác`...). Đoạn được tính từ địa danh trước đó, nên `"giờ mình đang ở Huế chứ không còn ở Đà Nẵng"` → Huế.
- Nghề: chỉ nhận cụm `... engineer/developer/manager/...` hoặc nghề tiếng Việt trong danh sách khi đứng ngay sau `làm` / `là` / `sang` / `nghề`; bỏ mệnh đề chứa "đùa" và cụm đứng sau `không còn`.
- Tên: sau `mình tên là` / `tên mình là`, lấy các từ viết hoa liên tiếp (tránh nhầm "corgi tên Bơ").
- Đồ uống/món ăn/thú cưng: mẫu `... yêu thích là X`, `mình nuôi (một bé) X`; giá trị chứa từ hỏi (`gì`, `đâu`, `nào`) bị loại.

**Tách user/thread:** Advanced dùng key `"<user_id>::<thread_id>"` trong compact memory, nên hai user dùng cùng tên thread không lẫn lịch sử. Baseline khoá lịch sử theo `thread_id`, nên cùng user sang thread mới vẫn bắt đầu trống.

**Bảo vệ đường dẫn** (`UserProfileStore.path_for`): ký tự ngoài `[A-Za-z0-9_-]` đổi thành `_`. Nếu ID bị thay đổi thì thêm 10 ký tự SHA-1 của ID gốc (`a.b` và `a_b` ra hai file khác nhau). Cuối cùng kiểm tra `resolve().is_relative_to(root)`; ID rỗng hoặc thoát root → `ValueError`. Ghi bằng `write_bytes(utf-8)` để Windows không đổi `\n` → `\r\n` làm sai `file_size`.

**Compact** (`CompactMemoryManager.append`): sau khi thêm message, nếu `tokens(summary) + Σ tokens(messages) > threshold_tokens` và số message > `keep_messages` thì: phần cũ + summary trước đó (truyền vào dưới dạng message role `summary`) → `summarize_messages`; giữ nguyên `keep_messages` message cuối; `compactions += 1`. Summary gồm một dòng `Facts: name=...; location=...` (gộp bằng cùng logic correction) và tối đa 6 trích đoạn 60 ký tự của message user gần nhất. Vì độ dài bị chặn, summary luôn ngắn hơn lịch sử dài nó thay thế mà vẫn giữ fact qua nhiều lần nén.

**Thứ tự một lượt của Advanced** (`AdvancedAgent._reply_offline`): trích fact → `upsert_facts` vào `User.md` → append user → đo prompt = `tokens(User.md) + tokens(summary) + Σ tokens(recent)` (message hiện tại đã nằm trong recent, chỉ tính một lần) → sinh response bằng cách **đọc lại `User.md` từ đĩa** (`answer_from_facts`) → append assistant → `token_usage += tokens(user) + tokens(response)`.

**Response offline** (`answer_from_facts`, dùng chung cho hai agent): nếu message là yêu cầu nhắc lại (`?`, "nhắc lại", "tóm tắt", "là gì"), xác định field được hỏi từ từ khoá ("tên", "ở đâu", "nghề", "style", "đồ uống", "nuôi"...) rồi trả **chỉ giá trị hiện tại** của từng field. Không bao giờ liệt kê giá trị cũ. Baseline dùng fact gom trong RAM của chính thread đó; Advanced dùng `User.md`.

## Hai bảng benchmark CP4

Log: [`lab/results/benchmark.txt`](../../lab/results/benchmark.txt) (config mặc định: threshold 600 tokens, keep 4 messages).

**Standard benchmark** (10 conversation · 101 lượt · 14 câu recall)

| Agent    | Agent tokens only | Prompt tokens processed | Cross-session recall | Response quality | Memory growth (bytes) | Compactions |
|----------|------:|------:|-----:|-----:|----:|--:|
| Baseline | 2266 | 9969  | 0.00 | 2.00 | 0   | 0 |
| Advanced | 2308 | 20925 | 1.00 | 5.00 | 500 | 0 |

**Long-Context Stress benchmark** (1 conversation · 16 lượt · 3 câu recall)

| Agent    | Agent tokens only | Prompt tokens processed | Cross-session recall | Response quality | Memory growth (bytes) | Compactions |
|----------|------:|------:|-----:|-----:|----:|--:|
| Baseline | 2540 | 20989 | 0.00 | 2.00 | 0   | 0 |
| Advanced | 2576 | 8570  | 1.00 | 5.00 | 350 | 7 |

**Công thức quality (0–5)** (`benchmark.heuristic_quality`):
`quality = 1 (trả lời không rỗng) + 3 × (tỉ lệ chuỗi kỳ vọng xuất hiện) + 1 (nếu ≤ 300 ký tự)`; trả lời rỗng = 0, kẹp về [0, 5]. Đây là heuristic so khớp chuỗi + độ dài, **không** phải đánh giá ngữ nghĩa của một LLM thật. Baseline được 2.00 = 1 (không rỗng) + 0 + 1 (ngắn).

**Recall:** chuẩn hoá `NFC` + `casefold()` cả câu trả lời và chuỗi kỳ vọng; đủ hết = 1, một phần = 0.5, không có hoặc `expected` rỗng = 0; lấy trung bình trên các câu recall.

**Phạm vi đếm:**
- *Agent tokens only* = Σ (tokens user + tokens assistant) của **mọi** thread trong suite (training + recall), không cộng lịch sử lặp lại.
- *Prompt tokens processed* = Σ context thực sự đưa vào mỗi lượt. Baseline: toàn bộ lịch sử thread. Advanced: `User.md` + summary + recent.
- *Memory growth* = Σ kích thước `User.md` của các user trong suite sau − trước.
- *Compactions* = Σ số lần compact trên mọi thread của suite (kể cả thread recall).

**Giao thức:** mỗi suite tạo `TemporaryDirectory` mới, `dataclasses.replace(config, state_dir=tmp)` và hai agent mới. Mỗi conversation được nạp vào thread `<agent>::<conv>::train`, ngay sau đó mỗi câu recall dùng một thread mới `<agent>::<conv>::recall::<i>`. Agent chỉ nhận `question`; `expected_contains` chỉ đi vào hàm chấm. Hồ sơ được giữ giữa các conversation trong cùng suite.

**Đối chiếu hai lần chạy:** chạy `benchmark.py` hai lần liên tiếp, so sánh toàn bộ output → giống hệt từng byte (offline xác định + state tạm sạch cho mỗi suite).

## Phân tích và test CP5

**Recall qua instance mới.** Baseline được 0.00 ở cả hai suite: mọi câu recall hỏi trong thread mới, mà Baseline chỉ nhớ theo thread. Đây là hành vi đúng của đối chứng. Advanced được 1.00 vì `_offline_response` đọc `User.md` từ đĩa, không dựa vào RAM; test `test_advanced_recalls_after_instance_restart` và test cá nhân `test_cross_session_recall` tạo instance mới để chứng minh điều này.

**Correction.** Stress đổi nơi ở Huế → Đà Nẵng (ngược chiều với Standard), có thêm nhiễu "product manager chỉ là câu đùa" và "Hà Nội chỉ là nơi bay ra họp". Hồ sơ cuối của stress là `location: Đà Nẵng`, `profession: MLOps engineer`, và câu trả lời không nhắc Huế, Hà Nội hay product manager. Vì field đơn bị ghi đè nên câu trả lời không thể liệt kê đồng thời giá trị cũ và mới. Nếu chỉ chấm theo việc có chứa chuỗi đúng hay không thì kiểu liệt kê đó vẫn được điểm, dù sai về nghĩa.

**Vì sao Advanced tốn prompt hơn ở hội thoại ngắn (Standard: 20925 vs 9969, ×2.1).** Mỗi conversation Standard chỉ khoảng 10 câu ngắn (~250 tokens), luôn dưới ngưỡng 600 nên **không compact lần nào**. Advanced vẫn phải mang thêm `User.md` (~120 tokens khi đầy) vào **mọi** lượt, kể cả lượt "Đã ghi nhận.". Recent của Advanced thực chất cũng là toàn bộ lịch sử thread, nên chi phí cộng thêm là thuần overhead của hồ sơ. Đổi lại, recall tăng từ 0 lên 1. Với LLM thật, overhead này có thể giảm bằng cách chỉ chèn field liên quan tới câu hỏi.

**Compact ở thread dài (Stress: 8570 vs 20989, giảm ~59%).** Mỗi lượt stress ~150 tokens. Prompt của Baseline tăng tuyến tính theo số lượt (lượt thứ n xử lý lại n message), nên tổng tăng theo bậc hai. Advanced compact 7 lần, giữ prompt mỗi lượt quanh mức `profile + summary(≤ ~130 tokens) + 4 recent`, nên tổng chỉ tăng tuyến tính. *Agent tokens only* của hai agent gần bằng nhau (2540 vs 2576). Chênh lệch chi phí nằm ở phần context được xử lý lại, không nằm ở nội dung hội thoại.

**Memory growth.** 500 bytes (Standard) và 350 bytes (Stress) là chi phí lưu trữ thật và tăng theo số field. `response_style` và `interests` dùng union nên có thể phình mãi (style Standard đã có 6 đặc điểm). Đây là lý do memory decay (bonus B2) có ý nghĩa.

**Rủi ro và giới hạn:**
- Heuristic dựa trên từ khoá và danh sách địa danh của `vi_text`: địa danh ngoài danh sách, nghề không có đuôi tiếng Anh hoặc không nằm trong danh sách tiếng Việt sẽ bị bỏ qua. Một câu khẳng định sai ngữ cảnh (ví dụ "Mình ở Hà Nội 2 ngày") vẫn có thể ghi đè nơi ở.
- Summary chỉ giữ fact thuộc schema + 6 trích đoạn 60 ký tự. Chi tiết tin tức trong stress (Artemis III, X-59, WMO...) bị mất phần lớn. Test prompt-load chỉ chứng minh summary làm giảm context, không chứng minh summary giữ đủ nội dung.
- Recall so khớp chuỗi không đánh giá tính đúng ngữ nghĩa; quality là heuristic tự định nghĩa.
- Token là ước lượng `len/4`, không phải tokenizer thật hay hoá đơn API.

**Bốn test cá nhân** ([`lab/tests/student/test_agents.py`](../../lab/tests/student/test_agents.py), log [`pytest-student.txt`](../../lab/results/pytest-student.txt): 4 passed). Tất cả dùng `tmp_path`, ngưỡng compact 80/keep 2, và dữ liệu **ngoài dataset** (Hoàng Yến, Cần Thơ, Quy Nhơn, Vũng Tàu, data engineer):
1. `test_user_markdown_read_write_edit`: đọc file chưa có, ghi/đọc lại bằng instance mới, edit chỉ thay lần đầu, edit chuỗi không có → False, `file_size` đúng byte, `a.b` ≠ `a_b`, `../../etc` không thoát root, upsert ghi đè fact nhưng giữ dòng ghi chú.
2. `test_compact_trigger`: ≥ 2 lần compact, recent đúng nguyên văn và thứ tự, summary vẫn còn tên và nơi ở từ message đầu, summary < 1/2 phần lịch sử bị thay, thread khác không bị ảnh hưởng.
3. `test_cross_session_recall`: correction (Cần Thơ → Quy Nhơn), nhiễu "nơi đi họp", câu hỏi chứa địa danh cũ. Baseline nhớ trong thread cũ nhưng quên ở thread mới; Advanced instance mới nhớ đúng fact mới và không nhắc fact cũ; user khác không thấy hồ sơ.
4. `test_compact_reduces_prompt_load_on_long_thread`: 30 lượt dài. Advanced < Baseline; tổng prompt = Σ prompt từng lượt (không bỏ lượt, không đếm đôi); prompt mỗi lượt của Baseline tăng >10× còn Advanced bị chặn <3×; token hội thoại hai agent chênh <20%.

Log core: [`pytest-core.txt`](../../lab/results/pytest-core.txt) (27 passed). Toàn bộ `python lab/tools/test_lab.py -q`: 51 passed.

**Lỗi đã tìm được và cách sửa.** Khi chạy thử extraction trên toàn bộ dataset trước khi chạy benchmark, tôi in hồ sơ sau từng conversation và thấy:
- Sau conv-03, nơi ở vẫn là Đà Nẵng, và sau conv-06, nghề vẫn là backend engineer. Nguyên nhân: tôi tách mệnh đề theo từ "còn", làm `"chứ không còn ở Đà Nẵng"` mất phần "không" nên Đà Nẵng bị coi là khẳng định. Sửa: bỏ "còn" khỏi bộ tách mệnh đề và xét dấu hiệu phủ định trên đoạn văn bản kể từ thực thể trước đó.
- Regex nghề bắt cả `"sang MLOps engineer"` và `"phần sinh viên"` (conv-10). Sửa: nghề phải đứng ngay sau `làm/là/sang/nghề`.
- `"đồ uống yêu thích của mình là gì."` (không có `?`) lưu `favorite_drink = "gì"`. Sửa: loại giá trị chứa từ hỏi.

Kiểm lại: in lại hồ sơ theo từng conversation → Huế từ conv-03, MLOps engineer từ conv-06, đồ uống đúng. Sau đó toàn bộ test pass và recall 1.00 ở cả hai suite.

## Bonus và tự đánh giá

Không thực hiện bonus (B1 confidence threshold, B2 memory decay, B3 live mode). Bonus: 0/10.

Tự đánh giá phần bắt buộc (điểm cuối cùng do TA quyết định sau khi đọc code và vấn đáp):

| Mã | Tự chấm | Ghi chú |
|---|---:|---|
| C1 | 5/5 | estimator dùng chung |
| C2 | 10/10 | CRUD, path containment, chống trùng file |
| C3 | 15/15 | giữ recent, kế thừa summary, giảm prompt ở stress |
| C4 | 10/10 | |
| C5 | 15/15 | đọc `User.md` từ đĩa |
| C6 | 10/10 | heuristic có giới hạn đã nêu ở trên |
| C7 | 10/10 | |
| C8 | 10/10 | |
| C9 | 5/5 | |
| C10 | 10/10 | |
| **Tổng** | **100/100** | |

## AI, tài liệu tham khảo và khó khăn

- **Công cụ AI:** Claude Code (Anthropic) được dùng để đọc đề, đề xuất thiết kế và viết phần lớn code trong `lab/src/` (memory_store, hai agent, benchmark), 4 test cá nhân và bản nháp báo cáo này. Tôi đã chạy lại toàn bộ test, benchmark (2 lần) và checker trên máy, đối chiếu từng con số trong báo cáo với log ở `lab/results/`.
- **Tài liệu:** `docs/contracts.md`, `docs/student_guide.md`, `docs/CHECKPOINTS.md`, `docs/RUBRIC.md`, helper `lab/src/vi_text.py`, autograder `lab/tests/autograder/test_lab.py`.
- **Khó khăn:** phần khó nhất là phân biệt khẳng định thật với đính chính, phủ định và nhiễu bằng heuristic mà không khớp cứng câu chữ dataset. Ngoài ra cần cân bằng để summary vừa ngắn vừa không làm mất fact qua nhiều lần nén. Quyết định tách fact có cấu trúc (thay vì lưu câu nguyên văn) giúp correction đơn giản hơn: chỉ cần ghi đè một field, và câu trả lời không bao giờ chứa giá trị cũ.
