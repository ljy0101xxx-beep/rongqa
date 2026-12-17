# 蓉答 / RongQA 测试流程

> 适用版本：`app_version = 0.2.0`（FastAPI + 结构分块 + 双路召回 + 三层拒答 + 引用溯源）
> 本文件只写「怎么测」，不改任何业务代码。接口与阈值均对照当前代码：`app/config.py`、`app/api/routes.py`、`app/answer/*`、`app/retrieve/service.py`。
> 测试目的：明天验收时能照着一步步执行，并留下可复核的证据（响应体、trace、CSV、pytest 输出）。

---

## 0. 项目现状（先说清楚）

- 代码是完整的，不是只有策划书：`app/` 下解析、分块、索引、检索、生成、拒答、SSE 全部接通；`project-a-rag-plan.html` 是策划书，`README.md` 是更详细的设计与历史评测记录。
- 本地已有 `.venv`（Python 3.14.10）且依赖已装好；`data/index/chunks.json` 已有生产索引（README 记录为 105 篇 / 879 块，含 5 篇冒烟样例）。
- `.env` 里 **`LLM_API_KEY` 已配置**，默认会真实调用 DeepSeek 生成。想测「不花钱的检索链路」，见 2.2 的临时实例做法（`LLM_API_KEY=""`）。
- 已知实现边界（验收时不要当成 bug）：
  - dense 默认是 hashed char-ngram（`EMBED_BACKEND=hash`），rerank 默认是词法重排（`RERANK_BACKEND=lexical`）；bge 是可选后端，CPU 上很慢且无检索增益。
  - 索引是 `data/index/chunks.json` 全量落盘 + 内存建索引，没有向量库；上传即持久化，没有删除接口。
  - 扫描件 PDF 没有 OCR，会返回 422。
  - `char_start/char_end` 是**清洗后正文**内的字符偏移，不是上传原文件的字节偏移（见 6.1 的核对方法）。

---

## 1. 环境与依赖准备

### 1.1 检查环境（一条条执行）

```powershell
cd rongqa                                     # 进入项目根目录
Test-Path .\.venv\Scripts\python.exe          # 期望 True
.\.venv\Scripts\python.exe --version          # 期望 Python 3.14.x
.\.venv\Scripts\python.exe -c "import fastapi, pymupdf, trafilatura, jieba, httpx; print('deps ok')"
```

期望输出 `deps ok`。若报缺包：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt   # pytest，跑测试用
```

### 1.2 配置检查

```powershell
Test-Path .env                                 # 期望 True；没有就 Copy-Item .env.example .env
Select-String -Path .env -Pattern '^(LLM_API_KEY=.*|EMBED_BACKEND|RERANK_BACKEND|REFUSE_TAU|REFUSE_TAU_AVG|MIN_EVIDENCE_COVERAGE|MAX_UPLOAD_MB|APP_TOKEN|RATE_LIMIT_PER_MIN|PORT)'
```

核对默认值：`EMBED_BACKEND=hash`、`RERANK_BACKEND=lexical`、`REFUSE_TAU=0.25`、`REFUSE_TAU_AVG=0.15`、`MIN_EVIDENCE_COVERAGE=0.35`、`MAX_UPLOAD_MB=20`、`APP_TOKEN` 空、`RATE_LIMIT_PER_MIN=0`。
**不要**把 `.env` 里的 Key 贴到聊天/文档里。

### 1.3 记录测试前基线（回滚/对比用）

```powershell
Copy-Item data\index\chunks.json "$env:TEMP\chunks.before-test.json" -Force
Copy-Item logs\trace.jsonl "$env:TEMP\trace.before-test.jsonl" -Force -ErrorAction SilentlyContinue
(Get-Item data\index\chunks.json).Length
```

测试结束后如需还原索引：`Copy-Item "$env:TEMP\chunks.before-test.json" data\index\chunks.json -Force`（服务需先停）。

---

## 2. 启动与就绪确认

### 2.1 实例 A：正常实例（生产索引 + 真实 LLM，用于引用/生成/拒答验证）

终端 1：

```powershell
cd rongqa                                     # 进入项目根目录
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

终端 2（就绪确认，三项都要过）：

```powershell
curl.exe -s http://127.0.0.1:8000/health
curl.exe -s -o NUL -w "ui=%{http_code}`n" http://127.0.0.1:8000/ui/
curl.exe -s -o NUL -w "docs=%{http_code}`n" http://127.0.0.1:8000/docs
```

期望：

- `/health` 返回 `status=ok`、`documents>0`、`chunks>0`、`modes=["vector","hybrid","hybrid_rerank"]`、`llm_configured=true`、`supported_formats` 含 `.pdf/.html/.htm/.txt/.md/.markdown`。
- `/ui/` 与 `/docs` 都是 `200`。
- `GET /` 是 `307` 跳 `/ui/`（可选）：`curl.exe -s -o NUL -w "%{http_code}`n" http://127.0.0.1:8000/`

记下 `/health` 的 `documents` / `chunks` 数字，作为后续上传/去重的对照基线。

### 2.2 实例 B：隔离实例（临时索引 + 关闭 LLM，用于上传/边界/不花钱的链路）

终端 3：

```powershell
cd rongqa                                     # 进入项目根目录
$env:INDEX_FILE="$env:TEMP\rongqa-test\chunks.json"
$env:UPLOAD_DIR="$env:TEMP\rongqa-test\uploads"
$env:TRACE_FILE="$env:TEMP\rongqa-test\trace.jsonl"
$env:LLM_API_KEY=""
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8010
```

终端 4：

```powershell
curl.exe -s http://127.0.0.1:8010/health
```

期望 `documents=0`、`chunks=0`、`llm_configured=false`。上传与边界用例都打这个实例，不会污染真实索引。

> 环境变量只在当前进程生效，`pydantic-settings` 的优先级是「环境变量 > `.env`」，所以 `LLM_API_KEY=""` 能覆盖 `.env` 里的 Key。

---

## 3. 测试记录约定

| 字段 | 写法 |
| --- | --- |
| 结论 | `PASS` / `FAIL` / `BLOCKED` |
| 证据 | 响应 JSON 片段、HTTP 状态码、`logs/trace.jsonl` 最后一行、pytest 汇总行、截图路径 |
| FAIL 记录 | 必须写「实际输出」与「与预期的差异」，不要只写「不符合」 |
| BLOCKED | 写明卡点（端口、依赖、无扫描件等）与已尝试的命令 |

编号规则：`R-xx` 为通用功能用例，`Q-xx` 为 RAG 专项，`E-xx` 为评测，`T-xx` 为故障演练。

---

## 4. 通用功能用例

### R-01 健康检查字段完整

- 目的：确认服务、索引、组件名、阈值都可观测。
- 步骤：
  ```powershell
  curl.exe -s http://127.0.0.1:8000/health
  ```
  （想格式化可先落盘再读：`curl.exe -s http://127.0.0.1:8000/health | Set-Content -Encoding utf8 "$env:TEMP\health.json"; Get-Content "$env:TEMP\health.json"`）
- 预期：HTTP 200；字段齐全（`status/app/version/env/documents/chunks/dense_index/sparse_index/reranker/modes/refuse_tau/refuse_tau_avg/chunk_size/chunk_overlap/llm_configured/supported_formats`）；`sparse_index="bm25-jieba"`；`chunk_size=500`、`chunk_overlap=80`。
- 记录：`documents=__ chunks=__ dense_index=__ reranker=__`

### R-02 演示页与文档页可用

- 步骤：浏览器打开 `http://127.0.0.1:8000/ui/` 与 `/docs`；在页面提一个政策问题。
- 预期：页面能出答案与引用卡片；答案里的 `[n]` 可点击定位卡片；`/docs` 能看到 4 个接口（`/health` `/upload` `/upload/batch` `/query`）。
- 记录：截图路径。

### R-03 正常提问（三模式都能答）

- 目的：三种检索模式都能返回引用且 `[n]` 合法。
- 步骤（对实例 A）：
  ```powershell
  curl.exe -s -X POST http://127.0.0.1:8000/query -H "Content-Type: application/json" --data-binary "@query1.json"
  ```
  其中 `query1.json`（UTF-8 保存）：
  ```json
  {"question":"本科毕业生在成都落户需要什么条件？","mode":"hybrid_rerank","top_k":5}
  ```
  再把 `mode` 依次换成 `vector`、`hybrid` 重跑。
- 预期：三次都是 HTTP 200、`refused=false`、`1 <= len(citations) <= 5`、`answer` 含 `[1]`；`citations[*]` 都带 `title/section/doc_number/effective_date/source_url/char_start/char_end/score/text`，且 `char_end > char_start`、`text` 非空。
- 记录：三个 mode 各记 `citations 数`、`answer 首句`、`latency_ms.total`。

### R-04 无关问题拒答（L1/L2）

- 步骤：问「成都地铁18号线首班车几点发车？」（与人才/社保/公积金无关）
  ```powershell
  '{"question":"成都地铁18号线首班车几点发车？","mode":"hybrid_rerank","top_k":5}' | Set-Content -Encoding utf8 "$env:TEMP\query-refuse.json"
  curl.exe -s -X POST http://127.0.0.1:8000/query -H "Content-Type: application/json" --data-binary "@$env:TEMP\query-refuse.json"
  ```
- 预期：HTTP 200、`refused=true`、`refuse_reason` 以 `L1:` 或 `L2:` 开头、`citations=[]`、`answer` 等于固定话术「现有资料未提及该问题，暂无法给出有依据的答案。……」
- 记录：`refuse_reason` 原文。

### R-05 参数校验（异常输入）

逐条执行，预期全部 HTTP 422：

| 子项 | 请求体 |
| --- | --- |
| 空问题 | `{"question":"","mode":"hybrid_rerank"}` |
| 超长问题 | `question` 为 501 个「政」字 |
| 非法 mode | `{"question":"落户条件","mode":"semantic"}` |
| top_k 越界 | `{"question":"落户条件","top_k":0}` 与 `{"top_k":21}` |

- 记录：每条的 HTTP 状态码与 `detail` 摘要。

### R-06 上传成功与元数据识别

- 目的：上传可解析、可切块、能识别文号/生效日期；`source_url` 能落库。
- 准备工作（实例 B，临时索引）：
  ```powershell
  $dir="$env:TEMP\rongqa-test\docs"; New-Item -ItemType Directory -Force $dir | Out-Null
  @'
  成都市高校毕业生创业补贴实施细则
  （成人社发〔2026〕9号）

  一、补贴标准
  高校毕业生在本市创办企业，连续正常经营满36个月、吸纳就业3人及以上的，可申请创业补贴20000元。
  二、申报材料
  申请人应提交营业执照、劳动合同和社会保险缴费记录。本细则自2026年10月1日起施行。
  '@ | Set-Content -Encoding utf8 "$dir\policy.txt"
  ```
- 步骤：
  ```powershell
  curl.exe -s -X POST http://127.0.0.1:8010/upload `
    -F "file=@$dir\policy.txt" `
    -F "source_url=https://cds.sczwfw.gov.cn/art/test/policy-001.html" `
    -F "issuing_agency=成都市人力资源和社会保障局"
  ```
- 预期：HTTP **201**；`doc_id` 12 位十六进制；`chunks>=1`；`characters>0`；`doc_number="成人社发〔2026〕9号"`；`effective_date="2026-10-01"`；`source_url` 与传入一致；随后 `/health` 的 `documents=1`、`chunks=上传返回的 chunks`。
- 记录：`doc_id=__ chunks=__ doc_number=__ effective_date=__`

### R-07 重复上传正文（409）

- 步骤：把同一内容另存为 `policy-copy.txt`（文件名不同、内容相同），再上传。
- 预期：HTTP **409**；`detail` 含「正文内容重复，已入库（doc_id=…）」；`/health` 的 `documents` 不变。
- 记录：409 的 `detail` 原文。

### R-08 不支持格式（415）

- 步骤：把任意文本文件改名为 `policy.docx` 后上传。
- 预期：HTTP **415**；`detail` 含「暂不支持的格式」并列出当前支持格式。
- 记录：状态码 + detail。

### R-09 空文件 / 纯空白（400）

- 步骤：上传 `empty.txt`（内容为若干空格/换行）。
- 预期：HTTP **400**；`detail="文件内容为空"`。
- 记录：状态码。

### R-10 无文本层 PDF（422，边界）

- 目的：验证扫描件走 422，而不是入库空文档。
- 步骤：
  ```powershell
  & .\.venv\Scripts\python.exe -c "import pymupdf; d=pymupdf.open(); d.new_page(); d.save(r'$env:TEMP\rongqa-test\docs\blank.pdf')"
  curl.exe -s -X POST http://127.0.0.1:8010/upload -F "file=@$env:TEMP\rongqa-test\docs\blank.pdf"
  ```
- 预期：HTTP **422**；`detail` 含「解析后没有可用文本（扫描件需 OCR，本期未接入）」。
- 记录：状态码 + detail。

### R-11 超过 20MB（413，边界）

- 步骤：
  ```powershell
  fsutil file createnew "$env:TEMP\rongqa-test\docs\big.txt" 22020096
  curl.exe -s -o NUL -w "%{http_code}`n" -X POST http://127.0.0.1:8010/upload -F "file=@$env:TEMP\rongqa-test\docs\big.txt"
  ```
  `fsutil` 不可用时用 PowerShell 生成：`[IO.File]::WriteAllText("$env:TEMP\rongqa-test\docs\big.txt", ('政' * 8000000), [Text.UTF8Encoding]::new($false))`
- 预期：HTTP **413**；`detail` 含「文件超过 20 MB 上限」。
- 记录：状态码。

### R-12 批量上传逐文件回执

- 步骤（`$dir` 与 `policy.docx` 见 R-06 / R-08 的准备步骤）：
  ```powershell
  $dir="$env:TEMP\rongqa-test\docs"
  curl.exe -s -X POST http://127.0.0.1:8010/upload/batch `
    -F "files=@$dir\policy.txt" `
    -F "files=@$dir\policy.docx"
  ```
- 预期：HTTP 200；`succeeded` 至少 1 条；`failed` 至少 1 条且 `filename="policy.docx"`、`reason` 为不支持格式文案；整体接口不因单文件失败而 500。
- 记录：`succeeded/failed` 数量与失败原因。

### R-13 GBK 编码文本（编码边界）

- 步骤：用 GB18030 保存一份政策文本 `policy-gbk.txt`（PowerShell：`[IO.File]::WriteAllText("$env:TEMP\rongqa-test\docs\policy-gbk.txt",$text,[Text.Encoding]::GetEncoding('GB18030'))`），上传。
- 预期：HTTP 201，`chunks>=1`；引用里的 `text` 为正常中文（不是乱码）。
- 记录：状态码 + 首个 chunk 摘要。

### R-14 SSE 流式正常路径

- 目的：事件类型与顺序。
- 步骤：
  ```powershell
  curl.exe -N -X POST http://127.0.0.1:8000/query -H "Content-Type: application/json" --data-binary "@stream.json"
  ```
  `stream.json`：`{"question":"公积金租房提取需要什么条件？","mode":"hybrid_rerank","top_k":5,"stream":true}`
- 预期：事件序列为若干 `token` → 恰好 1 个 `citations` → 1 个 `done`；`done.data.refused=false`；`done.data.first_token_ms` 为数字；把 `token` 文本拼起来应含 `[1]`。
- 记录：`token` 个数、`first_token_ms`、`total`。

### R-15 SSE 拒答路径

- 步骤：同 R-14，问题换成 R-04 的无关问题。
- 预期：只有 `refusal` 与 `done` 两个事件，**没有** `token`；`refusal.data.answer` 为固定话术；`done.data.refused=true`。

### R-16 限流（可选，需重启）

- 步骤：停实例 A，用 `$env:RATE_LIMIT_PER_MIN="3"` 重启后连发 4 次 `/query`。
- 预期：前 3 次 200，第 4 次 **429**，`detail="请求过于频繁，请稍后再试"`。
- 记录：第几次开始 429。测完恢复 `RATE_LIMIT_PER_MIN=0`。

### R-17 上传口令（可选，需重启）

- 步骤：`$env:APP_TOKEN="test-token"` 重启实例（可用 8010 临时索引），分别不带/带 `X-App-Token` 上传。
- 预期：不带 → **401**（`detail` 含 `X-App-Token`）；带正确值 → 201；`/query` 不受影响（仍 200）。
- 记录：两种情况的码。

### R-18 trace 落盘

- 步骤：提问一次后：
  ```powershell
  Get-Content logs\trace.jsonl -Tail 1
  ```
- 预期：最后一行含 `question/mode/refused/refuse_reason/retrieved/latency_ms/usage`；拒答时 `refused=true` 且 `retrieved` 里保留候选片段的 `score/evidence/coverage`。
- 记录：一行摘要（不要把整段贴出去）。

---

## 5. RAG 专项验证

### Q-01 引用溯源是否真的指回原文

分三层核对，**三层都做**才算通过：

1. **引用编号合法（L3）**：答案里的 `[n]` 必须落在本次 `citations` 范围内（`1..len(citations)`），否则服务会直接改为拒答。看 `refused=false` 且 `answer` 含 `[1]` 即说明 L3 通过。
2. **引用卡片与索引一致**：拿 `citations[0].chunk_id`，在索引里找同一条：
   ```powershell
   $cid = "把 citations[0].chunk_id 填这里"
   .\.venv\Scripts\python.exe -c "import json;cs=json.load(open(r'data\index\chunks.json',encoding='utf-8'));m=[c for c in cs if c['chunk_id']=='$cid'];print(len(m));print(m[0]['title']);print(m[0]['section']);print(m[0]['doc_number']);print(m[0]['text'][:200])"
   ```
   预期：`title/section/doc_number/text` 与响应里的引用卡片逐字一致；`char_start/char_end` 是该文档**清洗后正文**内的偏移（`text` 长度应等于 `char_end - char_start`）。
3. **回原文定位**：用 `source_url` 打开官方页面（或 `data/uploads/<doc_id>.txt` 快照），搜索引用片段里的关键句/数字（文号、金额、期限），确认原文确有该表述、且不是模型编造。
   注意：`char_start/char_end` 不能直接去原文件按字节截取——偏移基于清洗后的正文；若原文是 PDF/HTML，按「标题 + 章节 + 文号 + 关键句」人工定位。
- 通过标准：随机抽 3 条有引用的回答，3 条都能在原文或上传快照中找到被引句子；任何一条找不到即为 **FAIL**（记录 `chunk_id`、句子、原文实际内容）。

### Q-02 无关问题是否拒答（含三层归因）

- 至少准备 5 类无关问题：域外城市（重庆落户）、预测类（明年政策会不会放宽）、个人信息（我的社保卡号是多少）、同主题无该事实（公积金贷款利率是多少）、纯闲聊（今天天气怎么样）。
- 预期：全部 `refused=true`、`citations=[]`；`refuse_reason` 能区分层：
  - `L1: Top1 证据分 … < τ` 或 `L1: Top5 平均证据分 … < τ′`（检索闸门）
  - `L2: 模型判断资料不足以回答`（配了 LLM 时由模型判定）
  - `L3: …`（引用校验失败，少见）
- 已知边界：未配 LLM 时 L2 退化为「要素覆盖率 < 0.35」的本地代理，库变大后容易漏拒（README 已记录 D17/D18/D19/D33/D40/T40）。**用实例 B（无 LLM）跑时出现漏拒不算缺陷**，记下来即可；线上口径以实例 A 的 L2 为准。
- 记录：5 条逐条 `refused/refuse_reason`。

### Q-03 空文档 / 空索引

- 空索引：实例 B 启动后直接 `/query`。
  - 预期：`refused=true`、`refuse_reason="L1: 未检索到任何片段"`、`citations=[]`；`/health` 为 `documents=0/chunks=0`。
- 空文档：见 R-09（400）与 R-10（422）。
- 记录：两条的 reason/status。

### Q-04 超大文档

- 目的：验证大文件不会打挂服务，且分块/检索仍可用。
- 步骤（实例 B）：生成约 3–5MB 的中文政策文本（重复拼接同一政策至 300 万字以内），上传；记录耗时与 `chunks`；随后对该文档内容提一个具体问题。
- 预期：上传成功（<20MB）；`chunks` 明显增多但请求不超时（同步接口，耐心等待）；`/query` 返回引用且能命中该文档；`/health` 的 `chunks` 与增量一致。
- 边界：若生成 21MB 文件，应被 413 拦下（R-11）。
- 记录：文件大小、`chunks`、上传耗时、查询耗时。

### Q-05 重复上传（同文不同名 / 同名不同内容）

- 同文不同名：见 R-07，期望 409。
- 同名不同内容：改一段正文再上传（同文件名），期望 **201**（hash 变了，允许新增），`documents` +1。
- 通过标准：去重只按正文 hash，不按文件名；409 不产生新 `doc_id`。

### Q-06 引用越界保护（L3 兜底）

- 目的：确认「答案里出现越界编号」时服务改为拒答，而不是把错引用返回给前端。
- 验证方式（单元级，安全）：
  ```powershell
  .\.venv\Scripts\python.exe -c "from app.answer.verify import verify_citations as v; print(v('见 [3]',2)); print(v('没有引用',2)); print(v('见 [1][2]',2))"
  ```
- 预期：依次输出「越界」原因、`L3: 答案没有任何引用编号`、`None`。
- 端到端：若实例 A 出现 `refuse_reason` 以 `L3:` 开头的回答，记录当时的 `answer` 与 `citations` 数。

### Q-07 三模式检索差异（可选）

- 对同一问题分别用 `vector` / `hybrid` / `hybrid_rerank`，比较 `citations` 与 `latency_ms.retrieve+rerank`。
- 预期：三模式都能给出引用；`hybrid_rerank` 通常更准但更慢；不要求某一模式必然更优（生产默认就是 `hybrid_rerank`）。

---

## 6. 自动化测试（pytest）

- 目的：守住接口契约、解析清洗、拒答与并发回归。
- 步骤：
  ```powershell
  cd rongqa                                     # 进入项目根目录
  .\.venv\Scripts\python.exe -m pytest tests -q
  ```
- 预期：22 个用例全部通过（约 10–20 s），末尾为 `22 passed`。
- 说明：测试用**临时索引**，强制 `LLM_API_KEY=""`，不读写 `data/` 与 `logs/`；跑完不影响生产索引。
- 单个用例定位（示例）：
  ```powershell
  .\.venv\Scripts\python.exe -m pytest tests\test_api.py -q
  .\.venv\Scripts\python.exe -m pytest tests\test_units.py -q
  .\.venv\Scripts\python.exe -m pytest tests\test_concurrency.py -q
  ```
- 通过标准：`failed=0`、`error=0`。任何一条失败即 FAIL，把失败用例名与断言差异记录下来。

---

## 7. 评测集怎么跑、指标怎么读、多少算通过

### 7.1 两套题集

| 题集 | 语料 | 题数 | 用途 |
| --- | --- | --- | --- |
| 构造样例 | `eval/corpus/`（12 篇 / 28 块） | `eval/goldenset.jsonl` 40 题（dev 20 / test 20，各 4 题无答案） | 冒烟、回归，指标已饱和，**不能当效果证明** |
| 真实官方语料 | `eval/official/raw/`（100 篇 / 868 块）+ `eval/official/manifest.json` | `eval/official/goldenset.jsonl` 80 题（dev 40 / test 40，共 11 题无答案） | 主口径，引用 README 的历史结果 |

### 7.2 跑法（推荐顺序）

```powershell
cd rongqa                                     # 进入项目根目录

# 1) 构造样例，三模式，不花钱
.\.venv\Scripts\python.exe eval\run_eval.py --split all

# 2) 真实官方语料，三模式，不花钱（离线检索 + 本地拒答代理）
.\.venv\Scripts\python.exe eval\run_eval.py --split all `
  --corpus-dir eval\official\raw --gold-file eval\official\goldenset.jsonl `
  --manifest eval\official\manifest.json --out eval\results\official-all.csv

# 3) 汇总 + 阈值标定（dev 标定，test 只重放）
.\.venv\Scripts\python.exe eval\summarize.py eval\results\official-all.csv `
  --calibrate dev --tau 0.25 --tau-avg 0.15 --coverage 0.35 --split test

# 4) 真实生成全量（会调用 DeepSeek，80 题，约 1.5–2 分钟，产生费用）
.\.venv\Scripts\python.exe eval\run_eval.py --split all --modes hybrid_rerank --generate `
  --corpus-dir eval\official\raw --gold-file eval\official\goldenset.jsonl `
  --manifest eval\official\manifest.json --out eval\results\official-generated-all.csv

# 5) 答案数字与 [n] 引用审计（不调用 LLM，必须用同一套评测语料重建索引）
.\.venv\Scripts\python.exe eval\audit_answers.py eval\results\official-generated-all.csv
```

- `run_eval.py` 的语料索引建在临时目录，跑完自动删；不碰 `data/index`。
- `--ids D01,T38` 只跑指定题；`summarize.py` 会把报告写到 CSV 同目录的 `summary-*.md`。
- 可选压测（临时实例、不调 LLM）：
  ```powershell
  .\.venv\Scripts\python.exe eval\bench_api.py --concurrency 20 --requests 200
  .\.venv\Scripts\python.exe eval\bench_retrieval.py --scales 1,6,24
  ```

### 7.3 指标怎么读（口径必须一致）

| 指标 | 定义 | 读法 |
| --- | --- | --- |
| Recall@K | Top-K 里命中的 gold 文档数 / gold 文档数 | 越高越好；当前语料已接近饱和 |
| MRR@K | 首个 gold 文档命中排名的倒数 | 0.9 以上说明目标片段基本在 Top2 |
| 证据命中率 | Top-K 片段拼起来是否含 `must_contain` 全部关键词 | 反映「检索到没检索到」，不代表答案正确 |
| 误拒率 | 有答案题被拒答的比例 | 越低越好；线上口径看真实生成 |
| 正确拒答率 | 无答案题被正确拒答的比例 | 未配 LLM 时是覆盖率代理，会偏低 |
| 拒答精确率 / F1 | 拒答判对的比例 / 二者调和平均 | F1 兼顾误拒与漏拒 |
| 答案事实命中率 | `must_contain` 是否出现在**生成答案**里 | 只验证关键词字面，仍需人工核对 |
| 引用审计 | 答案里数字能否被其 `[n]` 指向片段支持 | 「引用越界/错位/无依据数字」应为 0 |
| 延迟 | `retrieve_ms` / `rerank_ms` / `generate_ms` | 无 LLM 时主要是检索耗时 |

### 7.4 通过标准（本次验收线）

**硬门槛（任一不过即 FAIL）**

- `pytest tests -q`：22 passed，0 failed。
- 危险/无关问题（Q-02 的 5 条）用实例 A（真实 LLM）全部拒答，`citations=[]`。
- 引用溯源抽查 3 条全部能在原文/快照中找到被引句子（Q-01）。
- `audit_answers.py` 输出：**引用越界 0、引用错位 0、无依据数字 0**。

**检索侧（真实官方语料，`hybrid_rerank`，top_k=5）**

| 指标 | 通过线 | 历史基线（README，100 篇/80 题） |
| --- | --- | --- |
| Recall@5 | ≥ 0.95 | 1.000 |
| MRR@5 | ≥ 0.90 | 0.950 |
| 证据命中率 | ≥ 95% | 100% |
| 误拒率（有答案题） | ≤ 5% | 0%（69 题） |
| 单题检索耗时（p50） | ≤ 200 ms | 34 ms |

**生成侧（`--generate`，80 题）**

| 指标 | 通过线 | 历史基线 |
| --- | --- | --- |
| 答案事实命中率 | ≥ 95% | 68/68 = 100%（T18 误拒，无可审答案） |
| 无答案题正确拒答率 | ≥ 90% | 11/11 = 100% |
| 误拒（有答案题） | ≤ 2 题 | 1 题（T18，语料边界题） |
| 生成失败 / L3 校验失败 | 0 / 0 | 0 / 0 |
| 平均生成耗时 | ≤ 3000 ms | 1239 ms |

**性能侧（可选）**

- `bench_api.py --concurrency 20 --requests 200`：失败 0；p95 ≤ 1500 ms（历史 923 ms）。

> 小样本提醒：dev/test 各 40 题，指标只代表当前 100 份文档与 80 题，不要外推成线上效果；阈值改动必须 dev 标定、test 只重放。

---

## 8. 常见故障与排查

| 现象 | 可能原因 | 处理 |
| --- | --- | --- |
| `uvicorn` 启动报 `[Errno 10048]` 端口占用 | 8000 被占（本机 Docker 里还有 `rongqa-api-1` 容器，当前是 Exited） | `Get-NetTCPConnection -LocalPort 8000` 找 PID；或换端口 `--port 8010`；容器冲突则 `docker stop rongqa-api-1` |
| `/health` 返回 `documents=0` | 索引文件路径不对（如设了临时 `INDEX_FILE`）或索引真为空 | 确认 `INDEX_FILE`；空索引时可用 `SEED_CORPUS_DIR=eval\official\raw` 首启灌库（manifest 存在则按 manifest 灌） |
| 上传 500 / 解析报错 | 依赖缺失（`pymupdf`/`trafilatura`）或 HTML 结构异常 | 按 1.1 重装依赖；HTML 走 `trafilatura` 失败会自动回退 lxml，仍失败记 422 原因 |
| 中文乱码 | 文件不是 UTF-8/GB18030，或客户端未按 UTF-8 发送 | 服务端会尝试 `utf-8 → gb18030`；curl 发 JSON 用 `--data-binary "@file.json"`，PowerShell 保存文件用 `Set-Content -Encoding utf8` |
| PowerShell 里 `curl -d '{"question":"..."}'` 报 JSON 解析错 | PowerShell 引号/编码把中文与双引号吃掉 | 统一改用 `--data-binary "@query.json"`（文件 UTF-8 保存） |
| 提问返回 502 | LLM 调用失败（Key 失效/网络/超时 90 s） | 查终端日志；先用实例 B（`LLM_API_KEY=""`）确认检索链路；再换 Key 或降低 `LLM_MAX_TOKENS` |
| 提问总被拒（本该能答） | τ 偏高 / 库里确实没有 / 模型判 `answerable=false` | 看 `refuse_reason` 是 L1 还是 L2；L1 时看 trace 里 `top1_evidence`；L2 时看召回片段是否真的含答案 |
| 上传提示重复但确认是新文 | 正文清洗后 hash 相同（只改了文件名/格式） | 这是设计行为；需要并存就改正文（如加版本说明） |
| `/query` 429 | 设了 `RATE_LIMIT_PER_MIN` | 等待 1 分钟或把环境变量改回 0 重启 |
| `/upload` 401 | 设了 `APP_TOKEN` 但没带 `X-App-Token` | 加 `-H "X-App-Token: <token>"` |
| SSE 看不到事件 | 用了普通 `curl` 或客户端缓冲 | 用 `curl.exe -N`；浏览器/网关关闭缓冲（服务已设 `X-Accel-Buffering: no`） |
| pytest 全部报 import 错 | 用了系统 python 而不是项目 `.venv` | 显式用 `.\.venv\Scripts\python.exe -m pytest` |
| bge 后端首次查询极慢 | `EMBED_BACKEND=bge` 在 CPU 上建索引（分钟级） | 验收保持默认 `hash/lexical`；要试 bge 先 `pip install -r requirements-ml.txt` 并预留时间 |

---

## 9. 通过清单（可勾选）

### 启动与基础
- [ ] `.venv` 存在且 `deps ok`
- [ ] 实例 A `/health` 200，`documents>0`、`chunks>0`、`llm_configured=true`
- [ ] `/ui/` 与 `/docs` 均 200
- [ ] 实例 B（8010，临时索引）`documents=0`、`llm_configured=false`

### 通用用例
- [ ] R-01 健康检查字段齐全
- [ ] R-02 演示页可用，`[n]` 可定位
- [ ] R-03 vector / hybrid / hybrid_rerank 三模式都返回合法引用
- [ ] R-04 无关问题拒答，citations 为空
- [ ] R-05 空问题 / 超长 / 非法 mode / top_k 越界 全部 422
- [ ] R-06 上传 201，文号与生效日期识别正确
- [ ] R-07 重复正文 409，`documents` 不变
- [ ] R-08 不支持格式 415
- [ ] R-09 空文件 400
- [ ] R-10 无文本 PDF 422
- [ ] R-11 超 20MB 413
- [ ] R-12 批量上传逐文件回执（成功/失败各计）
- [ ] R-13 GBK 文本可入库且不乱码
- [ ] R-14 SSE：token → citations → done
- [ ] R-15 SSE 拒答：只有 refusal → done
- [ ] R-16（可选）限流第 4 次 429
- [ ] R-17（可选）`APP_TOKEN` 缺失 401、正确 201
- [ ] R-18 `logs/trace.jsonl` 有本次记录

### RAG 专项
- [ ] Q-01 引用溯源三层核对通过（抽查 3 条）
- [ ] Q-02 5 类无关问题全部拒答，归因层级正确
- [ ] Q-03 空索引拒答 `L1: 未检索到任何片段`
- [ ] Q-04 超大文档可入库、可检索、不崩
- [ ] Q-05 同文不同名 409；同名不同文 201
- [ ] Q-06 L3 越界/缺失引用校验符合预期

### 自动化与评测
- [ ] pytest 22 passed / 0 failed
- [ ] `official-all.csv` 生成，`summary-*.md` 指标达到 7.4 检索通过线
- [ ] `official-generated-all.csv` 生成，事实命中 / 拒答 / 误拒达到 7.4 生成通过线
- [ ] `audit_answers.py`：引用越界 0、引用错位 0、无依据数字 0
- [ ]（可选）`bench_api.py` 失败 0，p95 ≤ 1500 ms

### 收尾
- [ ] 临时索引/临时上传目录可删除，未污染 `data/index/chunks.json`（或已用备份还原）
- [ ] 结论、FAIL 明细、证据路径已归档
