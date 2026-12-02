# 文档问答智能体

上传一份文档 → 自动总结要点 → 针对这份文档提问，答案带原文出处。

- 零第三方依赖，只用 Python 标准库（3.8+）
- 支持 `.docx` / `.pdf` / `.txt` / `.md`
- 模型：DeepSeek `deepseek-chat`
- 存储：MySQL 8.0（`documents` / `doc_chunks` 两张表），也可切回 SQLite

---

## 它做什么

1. **自动总结**：上传后生成「一句话主旨 + 3~8 条要点 + 关键要求」
2. **基于原文问答**：只依据这份文档回答，每个结论标注 `[片段N]`，可展开看原文
3. **多轮追问**：支持「那这个呢」「还有吗」这类承接上文的问法
4. **拒答**：文档里没有的内容直接说「没有提到」，不拿常识补
5. **多文档**：左侧存多份，点哪份问哪份；同一份文件重复上传会自动去重
6. **可观测**：每次调用记录 tokens 与耗时，文档支持软删除与恢复，日志落盘

---

## 快速开始

```powershell
cd doc-agent
python scripts/init_db.py       # 建库 doc_agent + 建表
python app/server.py            # 启动，浏览器打开 http://127.0.0.1:8011
```

端口在 `.env` 的 `PORT` 里改。从旧版（JSON 存储）升级：

```powershell
python scripts/migrate_json.py
```

---

## 数据存储

| 表 | 存什么 |
|---|---|
| `documents` | 文档元信息 + 正文段落（JSON）+ 总结 |
| `doc_chunks` | 切片：正文块与表格块，`is_table` 区分 |

原始文件存在 `uploads/{content_md5}.docx|pdf`——**文件名就是内容哈希**，
所以同一份文件换个名字再传也会被识别为重复。

MySQL 用 **PyMySQL 长连接**：每个线程一条，`ping(reconnect=True)` 自动重连，
单次查询约 0.2ms。没装 PyMySQL 时自动降级为 `mysql.exe` 子进程（约 80ms），
保证换台机器也能跑。

降级路径有个坑：不能用 `--raw`，字段里的换行会破坏按行解析；
默认转义 + 取回时 `_unescape` 才是对的。

---

## 目录结构

```
doc-agent/
├── app/
│   ├── config.py        读 .env
│   ├── db.py            数据访问层（MySQL / SQLite，含转义还原）
│   ├── llm.py           DeepSeek 调用（urllib）
│   ├── docx_parser.py   docx 解析 + 目录过滤 + PDF 行合并
│   ├── pdf_text.py      PDF 文本提取（内容流 + ToUnicode CMap）
│   ├── retriever.py     切分 + BM25 检索（中文 bigram）
│   ├── store.py         文档增删查（SQL，按内容哈希去重，软删除）
│   ├── usage.py         token 与耗时统计
│   ├── logging_setup.py 日志（控制台 + logs/app.log 轮转）
│   ├── agent.py         总结 + 问答 + 查询改写
│   └── server.py        HTTP 服务（并发锁 / 分页 / 统计）
├── scripts/
│   ├── init_db.py       建库建表
│   ├── migrate_json.py  旧 JSON 数据迁移
│   ├── migrate_v3.py    usage_log 表 + deleted_at 字段
│   ├── selftest.py      端到端自测
│   ├── http_test.py     接口全链路
│   ├── test_v2.py       PDF / 去重 / 多轮 / 查询改写
│   └── test_v3.py       分页搜索 / 统计 / 软删恢复 / 日志
├── static/index.html    单文件前端
├── logs/app.log         运行日志（2MB 轮转，保留 3 份）
├── uploads/             原始文件（文件名=内容哈希）
└── data/                SQLite 文件（可选）/ 旧 JSON 备份
```

---

## 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/upload` | `{"name": "a.pdf", "data": "<base64>"}`，返回 `created` 标记是否新建 |
| POST | `/api/summarize` | `{"doc_id": "...", "force": true}` 强制重新生成 |
| POST | `/api/ask` | `{"doc_id": "...", "question": "...", "history": [...]}` |
| POST | `/api/ask/stream` | 同上，但返回 NDJSON 流（见下） |
| GET | `/api/docs?q=&offset=&limit=` | 文档列表（搜索 + 分页，加 `include_deleted=1` 看已删） |
| GET | `/api/docs/{id}` | 详情（含切片） |
| POST | `/api/docs/{id}/reparse` | 用当前解析器重新解析原文件 |
| POST | `/api/docs/{id}/restore` | 恢复软删除 |
| DELETE | `/api/docs/{id}` | 软删除（加 `?purge=1` 彻底删除） |
| GET | `/api/stats` | 用量统计（今日 / 累计 / 按动作） |

`/api/ask` 返回：

```json
{
  "answer": "「设计与实现」占 40 分 [片段28]。",
  "citations": [{"id": 28, "text": "序号 | 评价要素 ...", "is_table": 1, "score": 0}],
  "tokens": 1336,
  "context_chars": 1200,
  "retrieval": "bm25+rewrite"
}
```

`retrieval` 取值：`fulltext`（短文档给全文）、`bm25+rewrite`（长文档检索）。

### 流式接口

`/api/ask/stream` 用 `Transfer-Encoding: chunked` 返回 NDJSON，一行一个事件：

```json
{"type":"meta","citations":[...],"retrieval":"bm25+rewrite","context_chars":9800}
{"type":"delta","text":"论文格式"}
{"type":"delta","text":"要求主要包括…"}
{"type":"done","tokens":6651}
```

前端用 `fetch` + `body.getReader()` 逐行解析，`delta` 到达就往气泡里追加。
不用 SSE 的 `EventSource`，因为这里要 POST 带 body。

实测（工作手册，684 字回答）：首字 **1.53 s**，共 448 个分块，
到达节奏约每 0.25 s 一屏。首字延迟里约 1.1 s 是检索 + 查询改写，
生成本身只占后面几秒。

---

## 六个设计取舍

**1. 正文和表格分开解析**

`docx` 里表格的文字也是 `<w:p>`，早先用 `root.iter()` 递归会把评阅表、
测试用例表全当正文。现在只看 `body` 的直接子级：`<w:p>` 进正文，
`<w:tbl>` 进表格块（`is_table=1`）。

**总结只用正文**（不会冒出「评阅表 10 分」），**问答两者都用**。

**2. 目录会被过滤**

Word 的目录是 TOC 域，每行是「标题 + Tab + 页码」。一段里超过六成是这种
格式就整段丢弃。目录常被包在 `<w:sdt>` 里，这个分支也要过滤。

**3. PDF 自己解析，不依赖外部转换器**

LibreOffice Kit 的 convert 只支持 Office→PDF，不支持反向；系统也没装
独立 soffice；Word COM 在受限环境里会卡死。

所以 `pdf_text.py` 直接解析 PDF 结构：扫对象 → 解压内容流 → 用字体的
`/ToUnicode` CMap 把字形码还原成文字 → 用 `Td` 的纵向位移判断换行。

两个关键细节：

- **字符宽度**：中文 PDF 多用 Type0 + Identity-H，**每个字形 2 字节**；
  简单字体是 1 字节。宽度从 CMap 的 `begincodespacerange` 推断
  （`<00>` = 1 字节，`<0000>` = 2 字节）。按错宽度解码会得到整篇乱码。
- **行重建**：PDF 提取出来是硬换行，要重建段落。规则是：
  短行（≤20 字且无标点）当标题单独成段；正文按句号/分号合并；
  页脚「— 3 —」剥掉；「前 言 毕业论文…」这类章节名挤在一行的情况按白名单拆开；
  汉字之间因字距产生的空格（「毕 业 论 文」）去掉。
- **`BT` 会重置文本矩阵**：BT 之后第一个 `Td` 是绝对定位，之后才是相对位移；
  不加这个判断，同一行文字会被切成碎片。

没有 ToUnicode 的双字节字体无法还原，直接丢弃对应文本——输出乱码比缺字更糟。

**4. 短文档给全文，长文档才检索**

正文 + 表格的总字数 ≤ `MAX_CONTEXT_CHARS`（默认 8000）时，整篇编号后给模型；
超过才走 BM25 召回 top-k。

**5. 长文档检索前先做查询改写**

BM25 是关键词匹配，用户问「他们最后部署的是哪个模型」和文档里的
「最终部署基线 v2」对不上。所以先让模型把问题改写成 3~6 个关键词，
再拼回原问题一起检索（`retrieval=bm25+rewrite`）。

**6. 解析器升级后可以原地刷新**

文档按内容哈希去重，改了文件名再传也不会新建记录——这带来一个副作用：
解析器修复后，旧记录还是旧结果。`POST /api/docs/{id}/reparse` 会用当前解析器
重新读 `uploads/` 里的原文件，覆盖正文与切片并清空旧总结。

**6. 引用编号必须对得上**

短文档按段落编号，表格块接在后面继续编号；长文档用切片编号。
模型引用的编号和前端能展开的内容是同一套。

---

## 实测

| 场景 | 结果 |
|---|---|
| PDF 上传（970 字，20 段） | ✅ 解析无乱码 |
| **5.3 MB 工作手册 PDF** | ✅ **48503 字 / 67 段**，总结 13 批 43 秒 |
| 同一文件改名重传 | ✅ `created=false`，返回原记录 |
| 多轮：发钱时间 → 社保卡没激活怎么办 | ✅ 正确承接上文 |
| 论文：他们最后部署的是哪个模型 | ✅ 基线 v2（检索改写生效） |
| 论文：评阅表里「设计与实现」占多少分 | ✅ 40 分 `[片段28（表）]` |
| 论文：食堂几点开门 | ✅ 明确拒答 |
| 手册：查重率要求 | ✅ 总相似比 ≤25%，并区分「题目重复率 10%」 |
| 手册：答辩委员会人数 | ✅ 委员会 ≥5 人、小组 ≥3 人 |

长文档总结走分批：每批约 8000 字，逐批摘要后再合并
（48503 字 → 13 批 → 43 秒 → 约 5.6 万 tokens）。

---

## 运行观测

**用量统计**（`/api/stats`，前端 header 也会显示今日调用次数）：

```
今日 3 次 / 5,120 tokens
按动作：[('ask', 2, 3286), ('summarize', 1, 1834)]
```

**日志**：`logs/app.log`，一行一条，2MB 轮转保留 3 份：

```
2026-12-02 13:09:46 INFO ask doc=b880efb1ee tokens=1834 ms=2440 retrieval=bm25+rewrite q=这份文档讲了什么
2026-12-02 13:09:47 INFO delete(soft) doc=b880efb1ee ok=True
2026-12-02 13:09:47 INFO restore doc=b880efb1ee ok=True
```

**并发保护**：同一文档的总结/问答会加锁，重复点击返回 429：

```
两路并发 → [(429, '这份文档正在处理中，请稍候再试'), (200, 941)]
```

---

## 限制

- PDF 解析只处理**文本型** PDF：扫描件没有文本层，会明确报错
- PDF 里的表格会退化成文本行，表格结构丢失
- 只做单文档问答，不跨文档对比
- MySQL 若无 PyMySQL 会降级到 `mysql.exe` 子进程（单次查询约 80ms），
  装上驱动即可恢复长连接
