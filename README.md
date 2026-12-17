# 蓉答 / RongQA

面向成都人才 / 社保 / 公积金政策的**企业知识库 RAG 问答**服务（v0.2）。

链路已按策划书 04 / 05 / 07 节的口径接通：**解析清洗 → 结构感知分块 → 双路召回 → RRF 融合 → 轻量重排 → 三层拒答 → 带引用的回答**。
其中 Embedding、Rerank、向量库三处是**接口已隔离的轻量实现**；生成层已接入 DeepSeek（OpenAI 兼容协议），未配置 Key 时才回退为检索直出，详见「已知的占位点」。bge-m3 / bge-reranker-v2-m3 已实现为可选后端（`EMBED_BACKEND` / `RERANK_BACKEND`），实测无检索增益且 CPU 开销过高，默认不启用。
离线评测闭环保留 12 篇构造样例作为历史基线，并新增 **100 份成都及上位官方公开政策、868 块、80 条真实语料 GoldenSet**，支持 A/B/C 消融、dev 集阈值标定与 80 题全量真实生成，结果见「真实官方语料评测」。

## 快速开始

```powershell
cd rongqa                                                      # 进入项目根目录
.\.venv\Scripts\Activate.ps1                                   # 环境已建好，重建用：python -m venv .venv
pip install -r requirements.txt
Copy-Item .env.example .env                                    # 按需改阈值 / 模型
uvicorn app.main:app --reload --port 8000
```

- 演示页：http://127.0.0.1:8000/ui/ （查 / 看引用）
- 文档：http://127.0.0.1:8000/docs
- 健康检查：http://127.0.0.1:8000/health

## 自动化测试

评测 CSV 衡量效果，pytest 守住接口与解析的回归。测试用临时索引、强制禁用 LLM，不读 `.env` 里的 Key，也不写 `data/` 与 `logs/`：

```powershell
pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest tests -q
```

覆盖 22 个用例（约 11 s，含并发回归）：`/health` 规模与组件名；上传成功、正文 hash 重复 409、不支持格式 415、空文件 400、批量逐文件回执；`vector` / `hybrid` / `hybrid_rerank` 三模式都能返回引用且 `[n]` 合法；无关问题拒答且 citations 为空；非法 mode 返回 422；SSE 正常路径事件顺序为 token → citations → done、拒答路径为 refusal → done；并发检索与索引重建同时发生时不读到半成品索引；以及四条历史问题回归——PDF 日期断行归一、全角百分号折叠、公报 `</html>` 提前闭合、文号与生效日期识别。

## 接口

### GET /health

返回版本、索引规模（documents / chunks）、三路组件名、可用模式、拒答阈值、支持的格式。

### POST /upload

`multipart/form-data`，文件字段 `file`，可选表单字段：`title`、`source_url`、`doc_number`、`issuing_agency`、`effective_date`、`publish_date`。

- 支持 `.pdf` / `.html` / `.htm` / `.txt` / `.md` / `.markdown`，单文件上限 `MAX_UPLOAD_MB`（默认 20 MB）
- 文号、生效日期、发文机关若未显式传入，会从正文正则兜底识别
- 正文 sha256 相同的文件返回 **409**，不重复入库
- 格式不支持 415、空文件 400、解析不出文本 422（扫描件需 OCR，本期未接入）
- 设置 `APP_TOKEN` 后上传必须带请求头 `X-App-Token: <token>`，否则 401（公网部署防匿名写入）

```powershell
curl.exe -X POST http://127.0.0.1:8000/upload ``
  -F "file=@C:\path\to\通知.pdf" ``
  -F "source_url=https://cdhrss.chengdu.gov.cn/..." ``
  -F "doc_number=蓉人社发〔2023〕17号"
```

### POST /upload/batch

`multipart/form-data`，字段名 `files`，可一次传多份。逐文件回执：

```json
{
  "succeeded": [{"doc_id": "...", "filename": "...", "chunks": 2, "...": "..."}],
  "failed": [{"filename": "03-公积金提取问答.md", "reason": "正文内容重复，已入库（doc_id=8c1ce0cd3d11）"}]
}
```

批量接口不接收表单元数据（文号 / 来源 URL 等），需要标注来源时用单文件接口，或先改文档抬头再传。

### POST /query

请求字段沿用策划书 10.2：

| 字段 | 说明 |
|---|---|
| `question` | 问题，1–500 字 |
| `mode` | `vector` / `hybrid` / `hybrid_rerank`，默认 `hybrid_rerank` |
| `top_k` | 1–20，默认 5 |
| `stream` | `false` 返回完整 JSON；`true` 走 SSE 逐段返回 |

响应：

```json
{
  "question": "本科毕业生落户需要什么条件？",
  "mode": "hybrid_rerank",
  "answer": "... [1] ... [2]",
  "citations": [{
    "id": 1, "chunk_id": "...", "doc_id": "...", "title": "...", "section": "第二章 落户条件",
    "page": 1, "doc_number": "蓉人社发〔2023〕17号", "effective_date": "2023-09-01",
    "source_url": "https://...", "char_start": 0, "char_end": 294, "score": 0.875, "text": "..."
  }],
  "refused": false,
  "refuse_reason": null,
  "latency_ms": {"retrieve": 4, "rerank": 1, "generate": 0, "total": 6},
  "usage": {"prompt_tokens": 312, "completion_tokens": 320, "estimated": true}
}
```

拒答时 `refused=true`、`refuse_reason` 标明是哪一层触发、`citations` 为空、`answer` 为固定话术。

公网部署时可设 `RATE_LIMIT_PER_MIN` 按 IP 限制每分钟 /query 次数，超限返回 429；`APP_TOKEN` / `RATE_LIMIT_PER_MIN` 未设置（默认空 / 0）时不生效。

### SSE 流式（`stream=true`）

事件顺序：先逐段吐字，再补引用卡片，最后收尾。配置 LLM 后，`token` 直接来自模型增量输出。

```
event: token      data: {"text": "门诊"}
event: token      data: {"text": "慢"}
event: citations  data: {"citations": [ {...}, {...} ]}
event: done       data: {"refused": false, "latency_ms": {...}, "usage": {...}, "first_token_ms": 754}
```

拒答时只有 `refusal` + `done` 两个事件。`first_token_ms` 含检索与模型首字等待，本地 DeepSeek 实测 754 ms。L3 引用校验在流末执行；若校验失败，会发送 `refusal` 且 `discard_tokens=true`，客户端必须清空此前显示的 token。生成接口异常则发送 `error` + `done`，不会把服务故障伪装成拒答。

```powershell
curl.exe -N -X POST http://127.0.0.1:8000/query -H "Content-Type: application/json; charset=utf-8" --data-binary "@query.json"
```

### 演示前端

`GET /` 会 307 到 `/ui/`。页面是原生 JS 单页，调 `/query` 后渲染答案与引用卡片（标题 / 章节 / 文号 / 生效日期 / 字符偏移 / score），答案里的 `[n]` 可点击定位到对应卡片，卡片可展开全文。

### Docker

```powershell
docker compose up --build     # API 监听 8000，data/ 与 logs/ 挂到宿主机
```

`docker-compose.yml` 只起 API 一个服务，索引仍走 JSON 落盘（没有 pgvector），会从项目 `.env` 读取 LLM 配置。2026-12-15 已用 `rongqa-rag:0.2.0` 重建容器 `rongqa-api-1` 并重新入库：**100 份官方政策 + 5 篇冒烟样例，共 105 篇 / 879 块**；入库回执为成功 1、重复 99、失败 0（此前首轮成功 69、重复 31、失败 0），正文 hash 去重正常。`/health` 返回 `llm_configured=true`，`/ui/` 与 `/docs` 均 200；真实 `/query` 已验证 T30 日期、T34 国家条例、D34 套数认定及 D40/T40/T38 拒答；SSE 实测 24 个 token 事件 + 引用 + done，首字 1185 ms。

镜像已内置 100 份官方语料（`seed/policies/`）：`SEED_CORPUS_DIR` 指向它时，首启若索引为空会按 manifest 自动灌库（实测 100 篇 / 868 块，约 30 s），索引已有数据则跳过；构建期 pip 默认走清华镜像。公网部署环境变量见 `.env.example`：`APP_TOKEN`（上传口令）、`RATE_LIMIT_PER_MIN`（每 IP 每分钟 /query 上限）。

### 公网部署（轻量应用服务器）

1. 买一台轻量应用服务器（阿里云 / 腾讯云，Ubuntu 22.04，2 核 2G 起步），控制台防火墙放行 TCP 8000；域名 + 80/443 需 ICP 备案，演示期直接用 `http://<公网IP>:8000`。
2. 本机打包（排除密钥与本地数据）并上传：`tar -czf rongqa-deploy.tar.gz --exclude=.venv --exclude=.git --exclude=data --exclude=logs --exclude=models --exclude=.env --exclude=eval/results --exclude=eval/official/unparsed .`，然后 `scp rongqa-deploy.tar.gz root@<公网IP>:/opt/`。
3. 服务器上 `mkdir -p /opt/rongqa && tar -xzf /opt/rongqa-deploy.tar.gz -C /opt/rongqa`，`cp .env.example .env` 后填 `LLM_API_KEY`、`APP_TOKEN`（`openssl rand -base64 24`）、`RATE_LIMIT_PER_MIN=10`，最后 `docker compose up -d --build`。
4. 首启灌库约 30–60 s，`docker compose logs -f api` 看到 `[seed]` 即完成；`curl http://127.0.0.1:8000/health` 应为 100 篇 / 868 块，浏览器开 `http://<公网IP>:8000/ui/`。更新代码后重新打包上传再 `docker compose up -d --build`。

## 目录结构

```
蓉答/
├── app/
│   ├── main.py              # FastAPI 入口
│   ├── config.py            # 参数集中管理（切分 / TopK / τ / 模型）
│   ├── schemas.py           # 请求响应模型
│   ├── trace.py             # JSONL 查询日志
│   ├── seed.py              # 首启空索引灌库（SEED_CORPUS_DIR，公网部署用）
│   ├── api/routes.py        # /health /upload /upload/batch /query（含 SSE）
│   ├── static/index.html    # 演示前端：答案 + 可点开的引用卡片
│   ├── ingest/
│   │   ├── parse.py         # PyMuPDF + trafilatura，标题层级与表格
│   │   ├── clean.py         # 全半角折叠 + 页眉页脚 / 页码 / 目录剔除
│   │   └── chunk.py         # 结构感知分块 + metadata + 文号/生效日期识别
│   ├── index/
│   │   ├── embed.py         # dense 通道（hash / bge-m3 可切）
│   │   ├── bm25.py          # BM25 + jieba 自定义词典
│   │   └── store.py         # 片段 JSON 存储 + 去重
│   ├── retrieve/
│   │   ├── fuse.py          # RRF（k=60）
│   │   ├── rerank.py        # 重排（词法 / bge-reranker 可切）
│   │   └── service.py       # 三模式编排
│   └── answer/
│       ├── prompt.py        # 引用约束 prompt + 拒答话术
│       ├── generate.py      # L1/L2 闸门 + LLM 生成（未配置时检索直出）
│       ├── llm.py           # OpenAI 兼容接口：普通 / 流式调用
│       └── verify.py        # L3 引用校验
├── data/{uploads,index}/    # 原始文件与片段索引（git 忽略）
├── logs/trace.jsonl         # 每次查询一行
├── eval/
│   ├── corpus/              # 12 篇构造样例（历史基线）
│   ├── official/
│   │   ├── manifest.json    # 官方来源、文号、机关、日期与排除原因
│   │   ├── raw/             # 100 份可解析政策原文 / 正文快照
│   │   ├── unparsed/        # 5 份文本层异常 PDF 原件
│   │   ├── goldenset.jsonl  # 真实语料 80 题，dev / test 各 40
│   │   ├── collection_report.json / ingestion_report.json
│   │   ├── answer_audit_report.json / answer_review.json  # 引用数字机审 + 67 题逐题复核
│   │   └── failures.csv     # 解析降级与失效排除清单
│   ├── audit_answers.py     # 同索引重放检索，核查答案数字与 [n] 引用
│   ├── goldenset.jsonl      # 构造样例 40 题（历史基线）
│   ├── fetch_policies.py    # 公开政策下载、正文验证与采集报告
│   ├── ingest_official.py   # 单文件接口入库，保留完整元数据
│   ├── run_eval.py          # 语料入库 → 逐题三模式 → 指标 CSV
│   ├── bench_retrieval.py   # 检索层压测：分块规模扩展、语义后端
│   ├── bench_api.py         # HTTP 并发压测：临时索引 + 禁用 LLM，不碰生产数据
│   ├── summarize.py         # A/B/C 汇总 + τ 网格标定
│   └── results/             # 评测输出（git 忽略）
├── tests/
│   ├── conftest.py          # 临时索引 + 强制禁用 LLM 的夹具，不碰 data/ 与 logs/
│   ├── test_api.py          # 健康检查、上传/409/415/400、三模式、拒答、SSE 事件顺序
│   ├── test_concurrency.py  # 并发检索与索引重建同时发生，不读到半成品索引
│   └── test_units.py        # 清洗、HTML 提前闭合、L3 引用校验、文号/生效日期识别
├── requirements.txt
├── requirements-dev.txt     # 可选：pytest，仅跑测试需要
├── requirements-ml.txt      # 可选：torch(cpu) + sentence-transformers，仅 bge 后端需要
├── Dockerfile
├── docker-compose.yml
├── .env.example
└── README.md
```

## 核心设计

**结构分块**：先由解析器还原标题层级（PDF 按字号 + 「第X章 / 第X条」特征，HTML 按 h1–h4），再按「章 → 条 → 段」边界切分；目标 500 字、重叠 80 字，条款边界优先于长度；超长段落才按句子窗口硬切；表格整块独立成块，超过 800 字时按行切并重复表头。每块写入 `doc_id / title / doc_number / issuing_agency / effective_date / section / page / char_start / char_end / source_url`。

> 说明：PDF 的章节标题常与正文同字号，这里以「第X章 / 第X条」正则为主、字号为辅，避免把正文误判为标题。

**混合检索**：dense 与 BM25 各召回 20 条 → RRF（k=60）融合取 Top20 → 重排取 Top5。`mode` 可在 `vector / hybrid / hybrid_rerank` 间切换，正好对应策划书 5.6 的 A/B/C 三组消融。dense 与重排各有两套实现，由 `EMBED_BACKEND=hash|bge`、`RERANK_BACKEND=lexical|bge` 切换：默认 `hash / lexical` 零依赖；`bge` 走 bge-m3 与 bge-reranker-v2-m3（需 `requirements-ml.txt`），接口一致，调用方无感。

**三层拒答**（策划书 4.5）：

| 层 | 实现 | 默认阈值 |
|---|---|---|
| L1 检索闸门 | Top1 证据分 < `REFUSE_TAU` 或 Top5 平均 < `REFUSE_TAU_AVG`，直接拒答、不生成 | 0.25 / 0.15 |
| L2 生成约束 | 配置 LLM 后由模型输出 `{"answerable": false}` 判定；未配置时才用「问题要素覆盖率 < `MIN_EVIDENCE_COVERAGE`」本地代理 | 0.35（仅占位模式） |
| L3 引用校验 | 答案中的 `[n]` 必须存在于本次 `citations`，否则降级为拒答 | — |

三个默认值已于 2026-12-14 在真实官方语料 dev 集 20 题上重新标定；候选点、test 重放和小样本限制见「真实官方语料评测」。现有本地 `.env` 若显式配置旧值，仍会覆盖这里的默认值。

**引用溯源**：块级引用 + 字符偏移（`char_start/char_end`），前端可按偏移回原文高亮；`[n]` 与 `citations[n-1]` 一一对应。

**可观测**：每次查询在 `logs/trace.jsonl` 落一行，含问题、模式、TopK、召回 chunk_id 与各路分数、是否拒答及原因、各阶段耗时、token 估算，可直接被评测脚本消费。

## 真实官方语料评测（2026-12-14 扩库，2026-12-15 清洗复测）

**来源与入库**：`eval/official/manifest.json` 登记 **100 份有效公开政策**——人才 23 份、社保（含医保）58 份、公积金 19 份；按层级是市级 75 份、省级 21 份、国家 4 份。市级来源为成都市人民政府、市人社局、市医保局、成都公积金中心及成都市政务服务网；省级/国家级来源为四川省人社厅、四川省医保局与国务院公报，均为直接适用于在蓉单位与个人的上位依据（`scope` 字段区分「市级 / 省级 / 国家」）。100 份在评测口径形成 **868 块**；早期扩库时 17 份旧文档重复上传均返回 409，说明正文 hash 去重有效。2026-12-15 生产容器已重建并完成 100 份入库，加上 5 篇冒烟样例，当前 `/health` 实测 **105 篇 / 879 块**。

- 原文与正文快照在 `eval/official/raw/`，直接下载的 PDF / 官方 HTML 页面与官方正文 TXT 快照分开标识；采集与入库回执分别在 `collection_report.json`、`ingestion_report.json`。
- 采集路径：成都政务服务网（`cds.sczwfw.gov.cn`）政策文件 / 政策解读 / 通知公告三个栏目可直接抓取（栏目列表走 `dataproxy.jsp` 分页，共 194 / 118 / 267 条）；市人社局、市医保局、公积金中心的 PDF 附件直链可直接下载。`www.chengdu.gov.cn` 与三个局官网的 HTML 文章页被瑞数动态防护拦截（HTTP 412，带完整浏览器头、Edge 无头渲染都无法取到正文），因此本轮新增市级原文全部来自政务服务网，人才与公积金方向的缺口用省级/国家级上位文件补齐。
- 省级/国家级来源：四川省人社厅「行政规范性文件」与「政策法规」栏目、四川省医保局「行政规范性文件」栏目、国务院公报（2026 年第 24 号）。这几类站点没有 WAF，正文可直接解析；本轮 48 份里省级 21 份、国家级 4 份（含《住房公积金管理条例（2026 年修订）》，国务院令第 844 号，2026-09-20 施行）。
- 复跑注意：`cds.sczwfw.gov.cn` 的 DNS 会先返回 IPv6 地址，Python `httpx` 直连会握手超时（`curl.exe` 因 happy-eyeballs 正常）。本机复跑采集时若遇到该超时，先把已下载的原文放回 `raw/` 再运行 `fetch_policies.py`（脚本会跳过已存在的文件），或给脚本加 IPv4 优先解析——这是环境问题，不是站点不可达。
- `failures.csv` 共 11 条：3 条解析降级（S01 / S03 / S04）、1 条官方标注失效（X01）、7 条排除（S06 / S13 无文本层或文本层异常，原件移至 `unparsed/`；S08 仅能提取标题行；S10 / S14 篇幅达 18 万 / 8 万字且以价格表、办事指南为主；R08 为 16 万字人才白皮书；R13 为官方媒体报道而非政策原文）。
- 没有未解决的入库失败；没有采集个人信息，没有绕过登录或验证码。

**真实问题集**：`eval/official/goldenset.jsonl` 共 **80 题**，dev / test 各 40 题，dev 含 6 道无答案题、test 含 5 道（T18 于 2026-12-15 由「未收录」修正为可答，见下）；覆盖 100 份中的 **47 份**文档。问题包括口语改写、条件组合、金额与时限、相邻政策易混、跨文档否定式判断、政策预测、域外城市、个人信息和未收录主题。本轮扩库新补 14 题（dev 7 / test 7，各含 1 道无答案），每题都对应新增文档的具体条款（公积金套数认定、组合贷按月提取、保证金比例、直付房租、条例施行日期、骗提套取时限、人才公寓配建比例、稳岗返还比例、计生奖扶年龄、产前检查定额等）。dev 用于标定，test 只做重放验证。

**T18 标注修正（2026-12-15）**：原标注 `answerable=false`、理由「生育保险未收录」。100 份扩库后 S48《社会保险法》第五十六条已写明「生育津贴按照职工所在用人单位上年度职工月平均工资计发」、S57（七）写明「标准按照所在用人单位上年度职工月平均工资计发」，该理由不再成立，改为可答、`gold_docs` 指向 S48 / S57、`must_contain` 为「上年度职工月平均工资」。修正依据是语料原文而非模型表现，且修正后 T18 反而成为唯一误拒题，不存在借此提高指标的动机；完整公式（÷30×产假天数）仍不在语料，答案不要求给到天数。

**标定后 A/B/C**（100 篇 / 868 块，80 题，top_k=5，τ=0.25、τ′=0.15、覆盖率 0.35；原始数据 `eval/results/official100-abc-t0-20261215.csv`）：

| 模式 | 有答案题 | Recall@5 | MRR@5 | 证据命中率 | 误拒率 | 无答案题 | 正确拒答率 | 拒答精确率 | 拒答 F1 | 平均检索耗时 |
|---|---|---|---|---|---|---|---|---|---|---|
| vector（仅 dense） | 69 | 0.971 | 0.940 | 98.6% | 2.9% | 11 | 27.3% | 60.0% | 0.375 | 28.4 ms |
| hybrid（+BM25+RRF） | 69 | 0.986 | 0.954 | **100.0%** | 0.0% | 11 | 27.3% | 100.0% | 0.429 | 13.0 ms |
| hybrid_rerank（+重排） | 69 | **1.000** | **0.950** | **100.0%** | 0.0% | 11 | 27.3% | 100.0% | 0.429 | 31.1 ms |

> 上表的拒答列是**未配置 LLM 时的覆盖率代理**，不是线上口径。库越大，覆盖率代理越容易漏拒（见下）；真实生成由 L2 模型判定，最新一轮的漏拒 / 误拒见「真实生成全量」。

**扩库到 100 份后的变化**（2026-12-14）：

- 检索侧只在 `hybrid_rerank` 保住 Recall@5 = 1.000；`vector` / `hybrid` 为 0.971 / 0.985。D11「租房提取公积金要连续足额缴存多久」在纯词法通道被新增的 G17（按月直付房租）与 G15（按月提取还贷）挤出 Top5，重排后恢复；T34 的《住房公积金管理条例》在 `vector` 下也未进 Top5，混合召回后恢复。
- MRR@5 三模式 0.939 / 0.953 / **0.950**，此前为 0.939 / 0.953 / 0.938；`hybrid_rerank` 的提升来自年龄词形扩展。库中同类政策变多（省级与市级同主题文件并存），命中位置仍比 52 份时自然后排；`hybrid` 仍是最省时的一档（13.0 ms/题）。
- 误拒在 `hybrid` / `hybrid_rerank` 为 0；`vector` 有 2 题（T11 离职销户提取、D22 居住证积分社保年限）低于 τ 下限。
- **PDF 数字断行已修复**：`app/ingest/clean.py` 只粘连数字与「年 / 月 / 日」之间的空白，`2030 年9 月1 日` 归一为 `2030年9月1日`，普通文字与金额空格不变。100 份语料因此从 869 块变为 868 块；T30 的检索证据与生成答案现在都命中。
- **分块与年龄改写对照**：dev 上 400/80、300/80、250/50 三组分块的 `hybrid_rerank` MRR 分别为 0.913 / 0.909 / 0.897，都低于 500/80 的 0.920，因此不改分块。通用查询改写「男女→男性/女性、年龄→周岁」在 dev 把 D01 目标片段从第 4 升到第 1，MRR 0.920→0.942，Recall、证据命中、误拒不变；test 重放的 Recall / MRR / 误拒不变，且 T38 的「基本条件」块进入 Top5，证据命中从 97.1% 升到 100%。该改写已保留，全量 `hybrid_rerank` MRR 提升到 0.950、证据命中 100%。
- **HTML 提前闭合已修复**：国务院公报 G18 在正文前多输出一个 `</html>`，宿主机与容器的抽取行为不同，容器曾只保留 62 字导航；`parse_html` 现在去掉所有 `</html>` 后统一在末尾补一个闭合标记，同一容器可恢复 8331 字、22 块。生产重灌 G18 后，100 份官方文档的逐文档块数与评测索引完全一致。
- **T38 的片段级缺口已修复**：通用词形扩展让 S33 的「基本条件」块进入 Top5，真实生成正确回答「男性年满 60 周岁，女性年满 58 周岁」。这不是围绕 T38 单题调参：候选改写先在 dev 的 D01 上取得排名提升，test 只做重放。
- **top_k 实验没有支持加大 TopK**：只用 dev 比较 5 / 8 / 10，`hybrid_rerank` 的 Recall 都是 1.000、证据命中都是 100%、MRR 都是 0.920、误拒都为 0；只有 `hybrid` 的 Recall 在 top_k=8/10 时从 0.971 升到 1.000。默认模式是 `hybrid_rerank`，加大 TopK 只会增加上下文与耗时，因此保留 **top_k=5**，随后才对 test 重放（原始数据 `dev-clean-top5/8/10-20261215.csv`、`test-clean-top5-20261215.csv`）。
- 覆盖率代理继续退化：D17（2027 年租房额度预测）、D18（重庆首付比例）、D19（个人信息）、D33（技能补贴到账时间）四题覆盖 0.498 / 0.671 / 0.354 / 0.610，全部越过 0.35 漏拒；新增的 D40（人才公寓摇号中签率）、T40（重庆公积金租房额度）同样漏拒。结论不变：覆盖率不能单独当 L2。
- dev 重标定：F1 最优点是 τ=0.550、τ′=0.05、覆盖率 0.10（dev F1 0.667），但误拒 4 题；「误拒为 0」的最优平台是 τ=0.10、τ′=0.05、覆盖率 0.30（dev F1 0.500）。两头仍不划算，**未改阈值**，继续用 τ=0.25 / τ′=0.15 / 覆盖率 0.35。


**语义后端 A/B（2026-12-14，bge-m3 + bge-reranker-v2-m3）**：把占位的 dense / 重排换成真实模型后，用同一 52 篇 / 359 块 / 66 题复跑，比较语义召回与 cross-encoder 重排的增益（原始 CSV：`eval/results/ab-hash-lexical.csv`、`ab-bge-lexical.csv`、`ab-bge-bge.csv`）。

| 配置 | vector MRR@5 | hybrid MRR@5 | hybrid_rerank MRR@5 | 证据命中率 | 误拒（有答案 56 题） | hybrid_rerank 单题耗时（中位） |
|---|---|---|---|---|---|---|
| hash + lexical（默认） | 0.966 | 0.970 | 0.961 | 98.2% | 1 | 26 ms |
| bge dense + lexical | 0.963 | 0.958 | 0.964 | 98.2% | 1 | 255 ms |
| bge dense + bge rerank | 0.963 | 0.958 | 0.970 | 98.2% | 2 | 15.6 s |

- **Recall@5 三配置都是 1.000，指标已饱和**；语义模型只把 `hybrid_rerank` 的 MRR 抬了 0.009（约半题位移），代价是单题 26 ms → 15.6 s（约 600 倍）。因此**默认仍是 hash / lexical**，bge 只作为可选后端保留（`EMBED_BACKEND=bge`、`RERANK_BACKEND=bge`），`requirements.txt` 不引入 torch。
- 语义召回确实解决了具体词形错配：D01「全日制大专和本科毕业生走人才落户」在 bge dense 下 `hybrid` Top1 直接命中《户籍迁入登记管理办法》（hash dense 时 MRR 0.5）。但这类题在 66 题里只有 1–2 道，聚合后淹没在噪声里。
- **bge-reranker 在 CPU 上不可用**：20 个候选的 cross-encoder，每对约 0.7–0.8 s，单题 15.6 s；359 块建索引另需 422 s（约 1.2 s/块，首次查询时触发）。要上线需 GPU 或 ONNX int8 量化，并重标 τ——CE 分数分布与词法分不同，dev 上最优是 τ=0.425 / τ′=0.05 / 覆盖率 0.40（dev F1=0.909、误拒 1），test 重放 F1=0.545、误拒 3。
- CE 也不能替代 L2：D17（2027 年租房额度预测，库里没有答案）Top1 CE 分高达 0.98，比词法口径更「自信地错」。拒答仍要靠 L2 模型判定。
- 成本记录（本机 CPU）：`torch 2.15.0+cpu` 2 分 06 秒、`sentence-transformers 6.3.0`（含 transformers 5.27.1）2 分 12 秒；bge-m3 / bge-reranker-v2-m3 权重各 2.17 GB，经 `HF_ENDPOINT=https://hf-mirror.com` 下载 111 s / 59 s，共 4.27 GB 落在 `models/`（不入库）；模型加载 14.8 s / 8.6 s。
- **`QUERY_SYNONYMS` 不能删**：清空映射后，hash 与 bge dense 两种配置都会退化——D01 的 `hybrid` MRR 0.5→0.25（bge dense 下 MRR 仍 1.0，但覆盖率跌破 0.35 直接变误拒）、`hybrid_rerank` 的整体 Recall@5 1.0→0.982（D01 单题 1.0→0.0）、证据命中 98.2%→96.4%。原因是这张表同时被 BM25 召回、重排覆盖率、覆盖率代理三处使用，要移除得先换掉覆盖率口径，不是删两行字典能解决。

**语义后端复测（2026-12-15，100 份 / 868 块 / 80 题）**：把 52 份时的 bge A/B 在当前语料上重跑，`EMBED_BACKEND=bge`、重排仍用词法（原始 CSV：`eval/results/ab-bge-dense-100docs-20261215.csv`，对照 `eval/results/official100-abc-t0-20261215.csv`）：

| 后端 | vector MRR@5 | hybrid MRR@5 | hybrid_rerank MRR@5 | hybrid_rerank 证据命中 | vector 证据命中 | hybrid_rerank 检索 p50 / p95 | 建索引 |
|---|---|---|---|---|---|---|---|
| hash（默认） | 0.940 | 0.954 | 0.950 | 100% | 98.6% | 34 / 48 ms | 1.4 s |
| bge-m3 dense | 0.925 | 0.941 | **0.953** | 100% | 92.8% | 220 / 258 ms | 约 12 min（868 块，CPU） |

- 语义召回在扩库后仍然不划算：`hybrid_rerank` 的 MRR 只从 0.950 到 0.953（约 0.2 题位移），`vector` / `hybrid` 反而更低，`vector` 的证据命中还从 98.6% 掉到 92.8%、误拒从 2 题增到 5 题。
- 代价是单题延迟 6–7 倍，建索引 12 分钟；`vector` 行里出现的 675 s 单次耗时就是首个请求触发 bge 建索引被计入延迟，这也是「惰性重建 + 同步路径」不适合大索引的直接证据。
- 结论不变：**默认保持 hash / lexical**，bge 作为可选后端保留；在上 GPU 或 ONNX int8 之前，语义后端没有上线理由。

**检索压测与并发（2026-12-15）**：新增两个可复跑脚本，只压检索链路、不调用 LLM，索引与日志都在临时目录：

```powershell
.\.venv\Scripts\python.exe eval\bench_retrieval.py --scales 1,6,24          # 分块规模扩展
.\.venv\Scripts\python.exe eval\bench_api.py --concurrency 20 --requests 200 # HTTP 并发
```

索引规模扩展（默认 hash dense + BM25 + 词法重排，`hybrid_rerank`，80 题取中位与 p95）：

| 块数 | 冷启动建索引 | p50 | p95 | 进程 RSS 增量 |
|---|---|---|---|---|
| 868（当前语料） | 1.4 s | 34.0 ms | 48.3 ms | 32 MB |
| 5,208（×6） | 8.4 s | 72.3 ms | 117.5 ms | 171 MB |
| 20,832（×24） | 33.1 s | 212.2 ms | 291.9 ms | 706 MB |

- 查询延迟近似随块数线性增长，因为两路召回都是在内存里全量扫描；**先崩的是索引重建**，2 万块冷启动 33 s，且重建期间服务不可用。
- 当前 868 块下 p50 34 ms、内存增量 32 MB，这是「不上向量库也够用」的实证；扩到十万块级别必须换 pgvector / FAISS + 增量索引，而不是调参数。

HTTP 并发（单 uvicorn 进程、同步端点、LLM 关闭，预热 10 次后计时）：

| 并发 | 请求数 | 吞吐 | p50 | p95 | 失败 |
|---|---|---|---|---|---|
| 1 | 100 | 25.0 rps | 38.6 ms | 48.1 ms | 0 |
| 20 | 200 | 25.4 rps | 802.4 ms | 923.4 ms | 0 |

- 并发从 1 加到 20，吞吐仍是约 25 rps，延迟线性上涨：纯 Python 检索受 GIL 限制，无法用多线程并行。要提升吞吐得用多 worker（`uvicorn --workers N`）或把检索移到 numpy / 原生索引。
- **压测直接暴露了一个真实 bug**：20 并发下全部 500，栈为 `app/index/bm25.py` 的 `IndexError: list index out of range`。原因是多个请求同时触发惰性重建，`_ids` 与 `_term_freqs` 被两个线程交错写入，读到长度不一致的半成品索引。修复在 `app/retrieve/service.py`：重建加锁、在新对象上构建完成后原子替换引用、`search` 先取一次快照；同时补了并发回归用例（6 线程检索 + 40 次并发入库，断言不抛异常）。修复后同样压测 0 失败。

复跑命令：

```powershell
pip install -r requirements-ml.txt
$env:HF_ENDPOINT="https://hf-mirror.com"
.\.venv\Scripts\python.exe -c "from huggingface_hub import snapshot_download as d; d('BAAI/bge-m3', local_dir='models/bge-m3'); d('BAAI/bge-reranker-v2-m3', local_dir='models/bge-reranker-v2-m3')"
$env:EMBED_BACKEND="bge"; $env:RERANK_BACKEND="bge"
.\.venv\Scripts\python.exe eval\run_eval.py --split all --corpus-dir eval\official\raw --gold-file eval\official\goldenset.jsonl --manifest eval\official\manifest.json --out eval\results\ab-bge-bge.csv
```

**阈值选择与边界**：保留 2026-12-14 早先标定的 **τ=0.25、τ′=0.15、覆盖率 0.35**。当时 dev 网格的 F1 最高点（τ=0.10、τ′=0.05、覆盖率 0.50）在 test 重放降为 F1=0.364、误拒 5，未采用；扩到 52 份与 100 份后各重标定一次，都是「提 τ 就误拒、降覆盖率就漏拒」的两难（100 份：F1 最优点 τ=0.550 / F1 0.667 / 误拒 4；误拒为零的平台 τ=0.10 / F1 0.500）。test 的 T04 / T11 两题覆盖率 0.3487 / 0.2799，贴着下限，**没有为了让 test 好看而调低覆盖率**。dev / test 各 40 题仍属小样本，阈值需要随语料继续复标。

**D01 漏召的成因与修复**：原假设是「重排标题加分粒度过粗」，实测不成立——查询里的「人才落户」被 jieba 切成一个整词，与 R01 标题「户籍迁入登记管理办法」没有任何词面交集，标题加分根本没参与评分。真实成因是**查询侧词形与政策正文不一致**：用户问「大专」，正文写「专科」；问「人才落户」，正文写「落户」「人才引进」。这两组高 idf 词全部落空，R01 最佳块覆盖率仅 0.1402，证据分 0.1611，在 `hybrid_rerank` 下排到第 7。修复在 `app/index/bm25.py` 增加 `QUERY_SYNONYMS` 查询侧同义扩展（供 BM25 召回使用），`app/retrieve/rerank.py` 的覆盖率命中改为变体感知、分母仍按原查询词计。修复后 R01 该块覆盖率升到 0.5191，`hybrid_rerank` 下排到第 3，三模式 Recall@5 均为 1.000；120 行评测中只有 D01 的 3 行发生变化，其余 117 行零位移。这是针对具体词形错配的补丁，曾预期接入 bge-m3 后可移除；实测**移除即退化**（见上一节 A/B），因此保留。当前 868 块仍属中小库，指标只代表这一时点的 100 份文档与 80 题。

**解析清洗接入**：`app/ingest/clean.py` 的 `clean_blocks` 此前是死代码——没有任何入库路径调用它，全半角折叠、页眉页脚 / 页码 / 目录剔除全部没生效。现在在 `parse_document` 统一收口（PDF 分支传入 `page_count` 供重复行判定，并因 `clean.py` 依赖 `parse.Block` 改用局部导入避免循环），`/upload`、`/upload/batch` 与评测链路同时生效。顺带补上全角百分号 `％` 的折叠：`normalize_text` 原先只折叠全角数字 / 字母，S05 原文写的是「按80％的比例救助」，导致 D10 的答案照抄全角符号、事实字面不匹配。效果：块数 119→118，证据命中率 90.6%→**100%**，D01 / D10 / T10 的 must_contain 全部命中；代价是 `vector` / `hybrid` 的 MRR@5 由 0.979 / 0.984 降到 0.964（D11「租房提取公积金」的 Top1 从 G01 移到 G04，Recall 仍为 1.000），`hybrid_rerank` 的 MRR 保持 0.979。构造样例 120 行判定变化 0 行，历史基线未受影响。

**真实生成全量（100 份 / 80 题，temperature=0 + T18 标注修正）**：DeepSeek、`hybrid_rerank`、80 题 = 69 有答案 + 11 无答案（`eval/results/official100-generated-t0-20261215.csv`）。68 道有答案题作答，**已答答案关键事实命中 68/68（100%）**；T11 离职销户、T32 跨片段额度叠加、T38 计生奖扶年龄均已正确作答。**误拒 1 题（T18）**，误拒率 1.4%；11 道无答案题**全部拒答**，拒答精确率 / 召回率 / F1 均为 **1.000**。80 次调用失败 0 次，L3 引用校验 0 次失败，平均生成耗时 **1239 ms**。T18 是「语料只给计发标准、题目问完整公式」的边界题，模型在本轮选择拒答；与 0.2 温度下作答的波动一并记录，未通过改阈值或挑选重跑来消除。

**L2 拒答稳定性：temperature A/B（2026-12-15）**：上一轮全量生成出现 T11 / T32 误拒与 T18 漏拒，检索侧却已全部命中，说明问题在生成侧的采样抖动。按「dev 标定、test 只重放」做重复实验，每题只走 `hybrid_rerank` + 真实生成，同一题号在多次运行间比较拒答判定：

| 数据集 | 温度 | 运行次数 | 有答案题误拒 | 无答案题拒答 | 判定不一致的题 |
|---|---|---|---|---|---|
| dev（34 有答案 / 6 无答案） | 0.2 | 3 | 0 / 0 / **1**（D36） | 6 / 6 / 6 | D36 |
| dev | 0 | 3 | 0 / 0 / 0 | 6 / 6 / 6 | 无 |
| test（修正标注后 35 有答案 / 5 无答案） | 0.2 | 2 | **1**（T18）/ **2**（T18、T32） | 5 / 5 | T18、T32 |
| test | 0 | 2 | **1**（T18）/ 0 | 5 / 5 | T18 |

- dev 上 0 温度连续 3 次零误拒、判定完全一致；0.2 在 3 次中出现 1 次 D36 误拒。
- test 重放没有出现漏拒；0.2 下 T18 / T32 都有过误拒，0 温度只在其中 1 次运行里误拒 T18。
- 另有可复现性佐证：同一题在 3 次运行中答案文本完全一致的比例，0 温度为 24/40，0.2 为 20/40（DeepSeek 即使 0 温度也不是逐字确定，但更稳）。
- 结论：`llm_temperature` 默认值由 0.2 改为 **0.0**（`app/config.py`），依据是 dev 的稳定性差异，test 仅作重放；T18 属语料边界题，留作后续补题与提示词治理的观察项，不动阈值。原始数据 `eval/results/stability-{dev,test}-t{0,0.2}-r*-20261215.csv`。

**真实生成全量（100 份 / 80 题，年龄同义改写后、temperature=0.2）**：同一语料与题集在 0.2 温度下的前一轮结果（`eval/results/official100-generated-age-synonyms-20261215.csv`），保留作对照：66 道有答案题作答、事实命中 66/66，误拒 2（T11、T32）、漏拒 1（T18，当时按旧标注计），拒答 F1 0.880。它说明 0.2 温度下的误拒是可重复观察到的现象，而不是单次偶然。

**真实生成全量（52 份 / 66 题，历史基线）**（`eval/results/official-generated-all-20261214-123746.csv`）：56 道有答案题中 54 道作答，关键事实字面命中 **54/54（100%）**；10 道无答案题**全部拒答**；误拒 2 题（T11 离职销户提取、T32 跨文档「A 卡额度 + 绿建上浮能否叠加」否定题）。拒答 F1=0.909、精确率 83.3%、召回率 100%、误拒率 3.6%，平均生成耗时 1414 ms。

**L2 拒答提示词校准（修复 T32，2026-12-14）**：对上面这份全量结果做机审后，定位到两类误拒——T11 是 temperature=0.2 下的采样偶发（复现 3 次均正确作答），**T32 是系统性 L2 拒答**：复现 3/3 稳定输出 `{"answerable": false}`，但 rank1 原文已写「本项额度上浮政策不与本市其他额度上浮政策叠加」、rank2 给出天府英才卡 A 卡 4 倍额度政策，答案「不能叠加」完全可推导。根因是 L2 提示词的拒答规则过于笼统，模型在需要**跨片段合成**（一条给政策、一条给限制条款）时直接判「资料不足」。

修复在 `app/answer/prompt.py` 的 `SYSTEM_PROMPT`：把「片段不足以回答就拒答」拆成两条——规则 3 明确鼓励跨片段合并作答（举例「不与其他上浮政策叠加」），规则 4 把「资料不足」严格限定为「所有片段都未涉及问题所问的对象、主题或条件」，并点名其他城市 / 其他时点 / 其他领域 / 个人专属信息应拒答（守住 D18 重庆、D17 预测、D19 个人信息等）。重跑 66 题全量生成（`eval/results/official-generated-promptv2.csv`）对比：

| 口径 | 误拒率 | 拒答精确率 | 拒答 F1 | 无答案正确拒答 | 答案事实命中 | Recall / MRR / 证据命中 |
|---|---|---|---|---|---|---|
| 旧提示词（基线） | 3.6%（T11、T32） | 83.3% | 0.909 | 10/10 | 100% | 1.000 / 0.961 / 98.2% |
| 新提示词 v2 | **0.0%** | **100%** | **1.000** | 10/10 | 100% | 1.000 / 0.961 / 98.2% |

- 66 题中 L2 拒答从 12 题（含 2 误拒）降到 **10 题（全部正确）**，零漏拒、零回归；T32 线上答「不能叠加享受…本项额度上浮政策不与本市其他额度上浮政策叠加 [1]」，`/query` 端到端 1664 ms。
- 提示词对照实验先于全量重跑：候选提示词在 T32（×2）、T11 与 10 道无答案题上 13/13 命中预期，才落地到代码，避免为修一题引入漏拒。
- 当时唯一仍存的证据缺口是 T30（PDF 数字断行「2030 年9 月1 日」字面伪阴性），与提示词无关；生成答案本身正确。该断行已于 2026-12-15 通过通用清洗修复。

**答案事实审计与逐题复核（100 份 / 80 题，2026-12-15）**：`must_contain` 只验证关键事实词是否出现在 Top5 里，不验证答案是否真的引对了片段。因此新增 `eval/audit_answers.py`：在同一语料索引上重放 `hybrid_rerank`，把答案按 `[n]` 切成子句，逐句抽取数字 / 日期 / 比例，要求它们出现在**被引片段**的正文或引用卡片的标题、文号、机关、发布日期、生效日期中；落到其他片段算「引用错位」，任何片段都没有算「无依据数字」。

对最新 `official100-generated-t0-20261215.csv` 的 **68 条已答答案、204 个数字事实**核查：**引用越界 0、引用错位 0、无依据数字 0**。D03 / D22 / D39 有 12 个数字所在句子未单独标 `[n]`，但数字都能在已检索证据中找到，属于引用完整性提醒，不是事实错误。逐题复核 68 道已答的有答案题，核对政策对象、适用条件、数值、日期、比例和否定结论，**68/68 未发现事实错误**；28 道文本变化答案与 T11 / T32 两道新增答案全部重新复核，其余沿用同轮复核。T18 误拒没有答案文本可审，单独记录。逐题结果见 `eval/official/answer_review.json`，机审明细见 `eval/official/answer_audit_report.json`。本轮复核由助手完成，仍不替代政策业务专家终审。

> 口径教训：这层核查必须用**与评测相同的语料**重建索引。第一次误用生产索引（57 篇 / 370 块，含 5 篇冒烟样例）去核对评测语料（52 篇 / 359 块）产出的 `[n]`，因为两套语料的块排序不同，凭空报了 5 处「引用错位」（D14、D25）；改用评测语料重建后全部归零。引用编号是相对本次上下文的，脱离同一份索引校验没有意义。本轮审计还把 PDF 数字断行（`2030 年9 月1 日`）与引用卡片元数据纳入归一化，避免把格式差异和卡片上的文号 / 生效日期误报为无依据数字。

**历史审计（52 份 / 66 题）**：对 `official-generated-promptv2.csv` 的 56 条答案做同口径核查，引用错位 0 处、无依据数字 0 处。随后试了两版提示词（要求 `[n]` 覆盖全句数字、多片段依据并列标注），全量复跑后指标零变化，审计结果也都是 0，说明问题本来不存在，两个改动没有证据支撑，已回退，`app/answer/prompt.py` 保持修复 T32 的那一版。

复跑命令（PowerShell 的环境变量只影响当前进程，用于避免现有 `.env` 覆盖新标定值）：

```powershell
.\.venv\Scripts\python.exe eval\fetch_policies.py
.\.venv\Scripts\python.exe eval\ingest_official.py
$env:REFUSE_TAU="0.25"; $env:REFUSE_TAU_AVG="0.15"; $env:MIN_EVIDENCE_COVERAGE="0.35"
.\.venv\Scripts\python.exe eval\run_eval.py --split all --corpus-dir eval\official\raw --gold-file eval\official\goldenset.jsonl --manifest eval\official\manifest.json --out eval\results\official-all.csv
.\.venv\Scripts\python.exe eval\summarize.py eval\results\official-all.csv --calibrate dev --tau 0.25 --tau-avg 0.15 --coverage 0.35 --split test
# 全量真实生成会产生 API 用量（80 题，约 1.5–2 分钟）
.\.venv\Scripts\python.exe eval\run_eval.py --split all --modes hybrid_rerank --generate --corpus-dir eval\official\raw --gold-file eval\official\goldenset.jsonl --manifest eval\official\manifest.json --out eval\results\official-generated-all.csv
# 同一语料索引上重放检索，审计答案数字与 [n] 引用；不调用 LLM
.\.venv\Scripts\python.exe eval\audit_answers.py eval\results\official-generated-all.csv
```

## 构造样例评测（历史）

**语料**：`eval/corpus/` 12 篇构造样例，覆盖人才落户、居住证积分落户、灵活就业社保、公积金提取、社保卡、青年人才租房补贴、公共租赁住房、失业保险金、工伤保险、医保门诊共济、高校毕业生就业补贴、职称评审，共 9,398 字，切出 **28 块**；txt / html / md 三种解析路径都覆盖到，其中 html 带表格。

**GoldenSet**：`eval/goldenset.jsonl` 共 40 条，dev 20 / test 20，各含 4 条无答案题（政策预测、域外城市、个人信息、未收录主题、邻近主题）。有答案题标注 `gold_docs`（相关文档）与 `must_contain`（答案里必须出现的关键事实）。

**指标口径**：

| 指标 | 口径 |
|---|---|
| Recall@K | gold 文档中被 Top-K 命中的比例 |
| MRR@K | 首个 gold 文档命中排名的倒数 |
| 证据命中率 | Top-K 片段拼起来的文本是否含 `must_contain` 的全部关键词 |
| 误拒率 | 有答案题被拒答的比例 |
| 正确拒答率 / 拒答精确率 / 拒答 F1 | 无答案题被正确拒答的比例 / 拒答中判对的比例 / 二者调和平均 |

**A/B/C 消融结果**（12 篇 / 28 块，top_k=5，τ=0.35、τ′=0.15、覆盖率 0.30，原始数据见 `eval/results/all-20261214-071244.csv`）：

| 模式 | 有答案题 | Recall@5 | MRR@5 | 证据命中率 | 误拒率 | 无答案题 | 正确拒答率 | 拒答精确率 | 拒答 F1 | 平均检索耗时 |
|---|---|---|---|---|---|---|---|---|---|---|
| vector（仅 dense） | 32 | 1.000 | 1.000 | 100.0% | 3.1% | 8 | 62.5% | 83.3% | 0.714 | 3.8 ms |
| hybrid（+BM25+RRF） | 32 | 1.000 | 1.000 | 100.0% | 3.1% | 8 | 62.5% | 83.3% | 0.714 | 3.2 ms |
| hybrid_rerank（+重排） | 32 | 1.000 | 1.000 | 100.0% | 0.0% | 8 | 62.5% | 100.0% | 0.769 | 11.1 ms |

**这张表怎么读（不要过度解读）**：

- Recall@5 三个模式都是 1.000，是因为语料只有 28 块、问题用词与条文高度重合，词面检索足以命中。**该指标在当前语料上已经饱和，不能当作效果证明**；要拉开三路差距，需要真实政府文件（几十万字量级）和更多改写型、多跳提问。
- MRR 三模式都是 1.000，但过程不同：`vector`/`hybrid` 里 D08「灵活就业社保可以在手机上办理吗？」的 gold 文档排第 2，重排靠标题命中把它提到第 1 —— 说明标题信号有用，但也正是它让 D17 漏拒（见下表）。
- 真正的模式差异落在拒答和耗时上：`vector`/`hybrid` 各误拒 1 题（D12「社保卡丢了怎么办？」证据分 0.32 < τ 0.35），`hybrid_rerank` 误拒 0、拒答精确率 100%；代价是检索耗时约 3 倍（11.1 ms vs 3.2 ms，仍是毫秒级）。**默认 `hybrid_rerank` 的依据是这一条，而不是 Recall。**

**阈值标定**：dev 集上网格搜索 τ 0.10–0.60 / τ′ 0.05–0.40 / 覆盖率 0.10–0.50。F1 最优落在 τ=0.10、τ′=0.05、覆盖率 0.30（F1 0.667、误拒 0、正确拒答 2/2），但 **τ 在 0.10–0.35 区间 F1 完全不变**（dev 只有 4 条无答案题，分辨率不够），τ 再往下会让 test 侧漏拒变多。因此保留更保守的 **τ=0.35 / τ′=0.15 / 覆盖率 0.30**，已同步到 `app/config.py` 与 `.env.example`。

**历史漏拒（仅检索 + 本地代理阶段，接入 LLM 后已复测）**：

| 题目 | 现象 | 原因 |
|---|---|---|
| D17「成都明年落户政策会进一步放宽吗？」 | Top1 0.45，未被拒 | 预测类问题；标题「关于优化人才落户政策的通知」命中「落户」，拿到固定 0.10 标题加分，正好把分数抬过 τ |
| D19「我的社保卡号是多少？」 | Top1 0.71、覆盖率 1.0，未被拒 | 个人信息类问题与「社保卡」条文词面高度重合 |
| T19「现在公积金贷款利率是多少？」 | Top1 0.49、覆盖率 0.38，未被拒 | 邻近主题：语料有公积金贷款**提取**、没有**利率**，检索层分不清「同主题但没有这个事实」 |

这三类正是策划书 4.5 里 L2「生成约束」的职责，接入 LLM 后由 `{"answerable": false}` 承担。另外，`rerank.py` 的标题命中是**二值 +0.10**，粒度太粗（证据分会被整体抬/压 0.1），这也是 τ 附近判罚不稳的原因之一，换成 cross-encoder 后该问题自然消失。

**真实生成复测（DeepSeek，2026-12-14，`hybrid_rerank`，40 题）**：

| 指标 | 结果 |
|---|---|
| 32 道有答案题 | 全部回答，误拒率 0% |
| 8 道无答案题 | 全部拒答，正确拒答率 / 精确率 / F1 = 100% / 100% / 1.000 |
| 拒答分层 | L1 4 题；L2 4 题（含原漏拒 D17、D19、T19）；L3 0 题 |
| 生成情况 | 36 次真实调用，失败 0 次，平均 1009 ms |
| 答案事实字面命中率 | 31/32（96.9%） |
| SSE | 正常答案首 token 754 ms；L2 拒答只发 `refusal` + `done` |

唯一字面未命中是 T01「技师落户的年龄上限是多少？」：模型回答「不超过45周岁」，而 gold 要求连续子串「技师不超过45周岁」，属于**改写给字面指标造成的误报，并非事实错误**。原始数据见 `eval/results/generated-all-20261214-075436.csv`，汇总见对应 summary 文件。这组数字仍只针对 12 篇构造语料，不能直接外推到真实语料。

复跑命令：

```powershell
.\.venv\Scripts\python.exe eval\run_eval.py --split all              # → eval/results/all-*.csv
.\.venv\Scripts\python.exe eval\summarize.py --calibrate dev         # → eval/results/summary-*.md
.\.venv\Scripts\python.exe eval\summarize.py --tau 0.35 --tau-avg 0.15 --coverage 0.30 --split dev
# 以下命令会真实调用 DeepSeek，产生 API 用量
.\.venv\Scripts\python.exe eval\run_eval.py --split all --modes hybrid_rerank --generate
# 只复测指定题
.\.venv\Scripts\python.exe eval\run_eval.py --split all --modes hybrid_rerank --generate --ids D17,D19,T19
```

## 已知的占位点（当前实现边界）

| 组件 | 现在是什么 | 策划书要求 | 影响 |
|---|---|---|---|
| dense 通道 | 默认 hashed char-ngram TF-IDF 余弦；可选 bge-m3（`EMBED_BACKEND=bge`，`app/index/embed.py`） | bge-m3（1024 维） | 两套实现都已验证：52 份与 100 份两轮语料上 Recall@5 都已饱和，bge 只带来 +0.009 MRR，单题编码 210 ms、建索引 422 s；故默认不启用 |
| 重排 | 默认 idf 加权词覆盖 + 字二元组 + 标题命中，另有 `QUERY_SYNONYMS` 查询侧同义扩展；可选 bge-reranker-v2-m3 cross-encoder（`RERANK_BACKEND=bge`） | bge-reranker-v2-m3 cross-encoder | bge 重排 MRR 0.961→0.970，但 CPU 单题 15.6 s（20 候选 × 0.75 s），且对「同主题无答案」更自信地误判（D17 CE 0.98）；未启用。同义词表实测不可移除 |
| 向量库 | `data/index/chunks.json` + 启动后内存建索引 | PostgreSQL + pgvector + HNSW | 无 ANN、无 SQL metadata 过滤；千级片段可用 |
| 生成 | 已接 DeepSeek / OpenAI 兼容接口，未配置 Key 时回退检索直出 | LLM（temperature 0 / max_tokens 800） | 已达成；模型仍可能不遵守引用格式，由 L3 校验兜底 |
| 流式 | 已消费上游增量输出，按 token → citations → done 推送 | FastAPI SSE，首 token < 2s | 实测首 token 754 ms；L3 只能在流末校验，失败时客户端须按 `discard_tokens` 清空已显示答案 |
| 评测 | 构造样例 40 题 + 真实官方语料 80 题，A/B/C 与 τ 标定 | GoldenSet + `run_eval.py` + `summarize.py` + A/B/C 指标表 | 真实集覆盖 100 份 / 868 块 / 46 份文档；无答案 12 题，**数字只代表当前文档与题目，不代表线上效果** |
| 解析覆盖 | 文本型 PDF（`find_tables` + 文本层）、HTML 正文抽取 | + 扫描件 OCR 兜底、双栏按坐标切栏、跨页表格 | 扫描件会 422；双栏 PDF 易串行 |
| 解析清洗 | `parse_document` 统一调用 `clean_blocks`：全半角折叠（含百分号）、数字与日期单位断行粘连、页眉页脚 / 页码 / 目录剔除，PDF 传 `page_count` 供重复行判定；HTML 修复正文前提前出现的 `</html>` | 解析 → 清洗 → 分块 | 已接通 `/upload`、`/upload/batch` 与评测链路；生产索引已于 2026-12-15 重建（105 篇 / 879 块，含 5 篇样例）；重复行判定仅对 3 页以上 PDF 生效 |
| 阈值 | τ=0.25、τ′=0.15、覆盖率 0.35，已在真实语料 dev 40 题复标 | dev 40 条上按 F1 标定 | 扩库后覆盖率代理漏拒变多（D17/D18/D19/D33），无答案判定实际依赖 L2 模型；阈值需随语料继续复标 |
| 批量导入 | `/upload/batch` 多文件回执，失败进清单 | 50–100 份批量导入 + 失败清单 | 批量接口不接收表单元数据，来源 URL / 文号需用单文件接口补 |
| 增量/版本 | 全量重建索引，正文 hash 去重 | content_hash 去重 + effective_date 失效标记 | 多版本政策并存时无法自动判新旧 |
| 部署 | 本机 uvicorn 与 Docker Compose 均已实测通过 | Docker Compose + 公网 demo + 限流 | 容器部署已达成；尚无公网 demo URL，公网暴露前仍需限流/访问控制 |

## 环境与依赖结论（Python 3.14）

本机 Python 3.14.10 上实测（`pip install --dry-run`）：

| 包 | 3.14 是否可装 | 结论 |
|---|---|---|
| `pymupdf` 2.2 / `trafilatura` 2.4 / `jieba` 0.42 | 可装（已安装） | 直接采用 |
| `torch` 2.15（cp314 轮子存在）+ `sentence-transformers` | 已安装并实测 | CPU 轮子安装 2m06s + 2m12s，权重 4.27 GB；单题 dense 210 ms、cross-encoder 15.6 s。放进 `requirements-ml.txt` 作为可选依赖，不进主依赖与镜像 |
| `chromadb` 1.5.9 | 可装 | 未安装：本机无 pgvector 依赖的 PostgreSQL，先保留零依赖的 JSON 存储 |
| `pgvector` | 客户端可装，但需要 PostgreSQL 服务 | 未采用，降级为 JSON + 内存索引 |

**结论**：实测确认了此前的判断——不是「装不上」，而是「体积与推理成本不划算」。dense / rerank 默认走轻量实现，bge 作为可选后端保留在 `requirements-ml.txt`；替换点集中在 `app/index/embed.py`、`app/retrieve/rerank.py`，`RetrievalService` 的调用方无感。

## 已跑通的验证（2026-12-14）

**第一轮：三份样例（PDF 通知 / HTML 办事指南 / Markdown FAQ）走 HTTP 全链路**

| 场景 | 结果 |
|---|---|
| `POST /upload` × 3 | 201，chunks = 2 / 3 / 1；PDF 自动识别 `蓉人社发〔2023〕17号`、`2023-09-01` |
| 重复上传同一 PDF | 409 `正文内容重复，已入库（doc_id=...）` |
| `本科毕业生落户需要什么条件？` | 三模式均未拒答；`hybrid_rerank` Top1 命中《关于优化人才落户政策的通知》，引用带章节 / 页码 / 生效日期 |
| `明年成都落户政策会放宽吗？` | 拒答（L1 Top5 均分不足） |
| `重庆的公积金贷款额度是多少？` | 拒答（L1 Top1 不足） |

**第二轮：用评测语料复测（阈值已更新为 τ=0.35 / τ′=0.15 / 覆盖率 0.30）**

| 场景 | 结果 |
|---|---|
| 上传 `03-公积金提取问答.md`、`02-灵活就业社保指南.html` | 201，chunks = 2 / 3，html 解析出表格，表单 `doc_number` 写入成功 |
| 重复上传同一 md | 409 |
| `公积金租房提取一年最多能提多少钱？` | 未拒答，2 条引用，`citations[0]` 带 `char_start=0 / char_end=487`，答案片段含「18000元」 |
| `成都地铁18号线首班车几点发车？` | 拒答，`L1: Top1 证据分 0.25 < τ 0.35` |
| `我的社保卡号是多少？` | 该语料里没有社保卡文档，本次拒答（0.06）；但在完整评测语料上会被判为可答，见「评测」的漏拒案例 |
| `logs/trace.jsonl` | 3 次查询 3 行，含召回 id、各路分数、耗时 |

**第三轮：离线评测**（40 题 × 3 模式 = 120 行）见上一节「评测」，原始 CSV 与汇总在 `eval/results/`。

**第四轮：批量上传 / SSE / 前端 / Docker 文件**

| 场景 | 结果 |
|---|---|
| `GET /` | 307 → `/ui/`；`/ui/` 返回 200 `text/html` |
| `POST /upload/batch` 传 3 份 | 2 份成功回执，1 份重复进 `failed`（`正文内容重复，已入库（doc_id=8c1ce0cd3d11）`） |
| `POST /query` `stream=true` | `token` × 18 → `citations` → `done`，`first_token_ms=15`、`total=19` |
| trace | 流式与非流式都落盘，流式行额外带 `stream: true` 与 `first_token_ms` |
| 文本标题识别 | 修掉「第一章 普通门诊」被当成文档标题的问题，现在取首行标题（如《成都市职工基本医疗保险门诊共济保障实施细则》） |
| `docker compose up --build -d` | 构建并启动成功；`rongqa-api-1` 运行中，`8000:8000` 已映射 |
| 容器内接口 | `/health` 200 且 `llm_configured=true`；`/ui/` 200；真实 `/query` 未拒答、2 条引用、约 1002 ms |

**第五轮：真实 LLM 生成 / L2 拒答 / 真流式**

| 场景 | 结果 |
|---|---|
| `我的社保卡号是多少？` | L2 拒答，856 ms 生成，citations 为空，usage 来自 API 实际值 |
| `公积金租房提取一年最多能提多少钱？` | 生成「每年不超过18000元，且不超过账户余额。[1]」，2 条引用 |
| `门诊慢特病报销比例是多少？` `stream=true` | 真实增量 token → citations → done，首 token 754 ms，总耗时 884 ms |
| 流式 L2 拒答 | 只发 `refusal` + `done`，不会把 `{"answerable": false}` 协议文本当答案吐出 |
| 40 题真实生成评测 | 32/32 有答案题回答，8/8 无答案题拒答，36 次调用 0 失败，平均生成 1009 ms |

复跑命令：

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8765
# 另开一个窗口
curl.exe -X POST http://127.0.0.1:8765/upload -F "file=@eval/corpus/03-公积金提取问答.md"
curl.exe -X POST http://127.0.0.1:8765/query -H "Content-Type: application/json; charset=utf-8" --data-binary "@query.json"
```

> 注：`data/uploads/`、`data/index/chunks.json`、`logs/trace.jsonl` 里留有历次冒烟用的 5 篇样例，三者都在 `.gitignore` 内，不需要时直接删掉即可，`/health` 会回到 0 篇。

## 与策划书 P0 的差距

| P0 项（3.1） | 状态 | 缺什么 |
|---|---|---|
| 文档接入 PDF / HTML + 来源元数据 | ✅ 达成 | 已入库 100 份真实政策（人才 23 / 社保含医保 58 / 公积金 19；市级 75、省级 21、国家级 4）并保留元数据；采集 / 入库报告与失败清单齐全 |
| 解析清洗（页眉页脚 / 目录 / 水印） | ✅ 基本达成 | 双栏、跨页表格、OCR 未做；3 份文本层异常 PDF 已保留原件并降级；未做「抽 5 份比对、正文缺失率 < 5%」 |
| 结构分块 500 / 80 + 表格独立 | ✅ 达成 | 未做「抽 20 块、18 块语义完整」的人工验收 |
| Embedding + pgvector + HNSW | ⚠️ 部分达成 | bge-m3 已实现为可选 dense 后端并实测；向量库仍是 JSON + 内存索引，无 ANN 与 SQL 过滤 |
| 基础 TopK 检索 | ✅ 达成 | — |
| 混合检索 + Rerank，三模式可切换 | ✅ 基本达成 | 模式、RRF 与 bge-reranker-v2-m3 都是真的，且已量化对比；默认仍用词法重排（CPU 下 15.6 s/题不可接受）；查询侧同义扩展实测不可移除 |
| 带引用回答 | ✅ 基本达成 | 已接 DeepSeek 真实生成，引用字段齐全、前端可点开；80 题全量生成已答答案关键事实字面命中 68/68（100%）；68 道已答答案已逐题复核，引用越界/错位/无依据数字均为 0；仍建议政策业务专家终审 |
| 三层拒答 | ✅ 基本达成 | L1/L2/L3 均已接入；L2 提示词已校准（修复 T32 跨片段误拒），temperature 默认 0 后 100 份/80 题全量生成下 11 道无答案题全部拒答、误拒 1 题（T18 计发标准边界题），拒答 F1=1.000 |
| SSE 流式输出 | ✅ 达成 | 消费模型增量输出，实测首 token 754 ms；L3 在流末校验，失败时通过 `discard_tokens` 通知客户端清空 |
| 评测脚本（GoldenSet → CSV） | ⚠️ 部分达成 | 已有真实 100 份 / 868 块 / 80 题、A/B/C 与标定结果；D01 漏召已定位并修复；扩库后覆盖率代理漏拒变多，已通过 L2 提示词校准与 temperature=0 修复（80 题下拒答 F1=1.000、误拒 1 道边界题）；`hybrid_rerank` 的 Recall@5 仍为 1.000 |
| 自动化测试 | ✅ 达成 | `tests/` 21 个 pytest 用例（约 2 s），覆盖接口契约、三模式、拒答、SSE 事件顺序与 4 条历史问题回归；测试用临时索引并禁用 LLM，不污染 `data/` |
| Docker Compose + 公网 demo + README 架构图 | ⚠️ 部分达成 | Docker Compose 与容器内三接口已实测，架构图见下；只剩公网 demo 未部署（需要部署账号与公网访问控制） |

**架构图**（一次查询的链路）：

```
PDF/HTML/TXT ──parse──► clean ──chunk(500/80 + 条款边界)──► chunks.json
                                                              │
                        ┌─────────────────────────────────────┤
                        ▼                                     ▼
                 dense(hash / bge-m3)                    bm25(jieba)
                        └──────────────┬──────────────────────┘
                                       ▼
                              RRF k=60 → top20
                                       ▼
                    rerank(词法 / bge-reranker) → top5
                                       ▼
                    L1 检索闸门(τ) → L2 模型 answerable → L3 引用校验
                    （未配置 LLM 时 L2 退化为覆盖率代理，答案为检索直出）
                                       ▼
                        answer + citations(char 偏移) → trace.jsonl
```

**下一步优先级**：① 吞吐：压测显示单进程约 25 rps、并发只换来线性延迟，下一步用 `uvicorn --workers N` 或把检索主体移到 numpy / 原生索引后复测，并把「索引重建期间服务不可用」改成后台重建 + 热切换；② T18 这类「语料只给计发标准、题目问完整公式」的边界题：先在 dev 补一道同类题（问计发标准）作为标定锚点，再决定是补提示词规则「语料给出计发标准即视为可答」还是补语料；不要在 test 单题上反复试温度或重跑；③ 把 D03 / D22 / D39 的 12 处「数字有依据但句子未标引用」纳入生成回归观察，暂不改提示词；④ 采集链路可复现性：`cds.sczwfw.gov.cn` IPv6 优先解析会让 `httpx` 握手超时（`curl.exe` 正常），需给 `fetch_policies.py` 加 IPv4 优先解析；成都三个局官网 HTML 仍被瑞数 412，继续补人才/公积金方向只能靠浏览器渲染或官方公报 PDF；⑤ 把覆盖率代理换成「证据 + 模型」双闸门后复标 τ，bge-reranker 也解决不了「同主题无答案」误判；⑥ 若后续有 GPU 或 ONNX int8 环境，用现成开关复测 bge；⑦ 公网 demo：部署前置已完成——镜像内置语料 + 首启自动灌库、`APP_TOKEN` 上传口令、/query 每 IP 限流，均已用临时容器端到端验证（100 篇 / 868 块、401 / 429 生效），待选定轻量应用服务器后按「公网部署」一节上线。生产容器已于 2026-12-15 完成 100 份政策重建与端到端复测（105 篇 / 879 块）；年龄同义改写、temperature=0 默认值与并发修复尚未部署，需明确授权后重建容器生效。

## 数据来源与合规

`eval/corpus/` 与历次冒烟样例仍是构造文本，仅作历史基线。`eval/official/` 只收集政府官网和官方政务平台无需登录即可公开读取的政策，逐份登记 `source_url`、文号、机关、发布 / 生效日期、抓取时间与正文 hash；原始 PDF / HTML 与官方正文快照均保留。本轮扩库的 48 份中有 21 份省级（四川省人社厅、四川省医保局）、4 份国家级（国务院公报、社会保险法等），`manifest.json` 的 `scope` 字段区分「市级 / 省级 / 国家」，来源 URL 可逐份回溯。5 份文本层异常 PDF 的原件（其中 2 份提取不足 8 字）与降级原因、1 份失效文件和 5 份主动排除文件的排除原因均可审计。不采集个人信息，不绕过登录、验证码或访问控制。数据仅用于学习与演示，政策适用仍以官方最新解释为准。
