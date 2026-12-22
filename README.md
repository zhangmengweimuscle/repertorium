# Repertorium · 资料分析入库台

[![Windows](https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-35483d)](https://github.com/zhangmengweimuscle/repertorium/releases)
[![Release](https://img.shields.io/github/v/release/zhangmengweimuscle/repertorium?color=2f6f4e)](https://github.com/zhangmengweimuscle/repertorium/releases/latest)
[![Python](https://img.shields.io/badge/runtime-Python%20stdlib-b05a36)](https://www.python.org/)
[![License](https://img.shields.io/badge/license-MIT-2f6f4e)](LICENSE)

> **把散落的业务资料，收成一份可读、可检索、可追溯的本地索引。**

Repertorium（拉丁语：索引、目录、汇编）是一个面向 Windows 的**本地优先文档分析入库台**。它把 DOC/WPS/XLS/ET 等旧办公文件，以及 DOCX/XLSX/CSV/HTML/Markdown/TXT 等现代格式，解析成有结构的规范内容、目录、表格和可定位的检索结果，再通过只读本机 HTTP API 交给阅读端或其它本机工具。

它默认只监听 `127.0.0.1`，不需要账号，不把资料上传到云端。配套的阅读端是 [Tabularium · 提数归档台](https://github.com/zhangmengweimuscle/tabularium)：**Repertorium 负责分析入库，Tabularium 负责阅读与写作**，两者共享接口，不共享数据库。

![Repertorium 运行页](docs/screenshots/overview.png)

## 目录

- [功能](#功能)
- [下载与启动](#下载与启动)
- [怎么退出](#怎么退出)
- [用 Tabularium 阅读](#用-tabularium-阅读)
- [界面](#界面)
- [本机只读 API](#本机只读-api)
- [架构与目录](#架构与目录)
- [开发与测试](#开发与测试)
- [隐私与安全](#隐私与安全)
- [已知边界](#已知边界)
- [许可证](#许可证)

## 功能

### 多格式入库

| 类型 | 格式 | 处理方式 |
|---|---|---|
| 现代文字 | `.docx` `.md` `.txt` `.html` / `.htm` | 原生解析；中文按实际文字子串检索 |
| 网页归档 | `.mht` / `.mhtml` | 解析 MIME `multipart/related` 的 HTML 主文档、quoted-printable/base64、MIME 字符集，以及 `cid:`/`Content-Location` 内嵌栅格图片 |
| 现代表格 | `.xlsx` `.csv` | 保留工作表、隐藏表、合并范围、机器值与显示值 |
| 旧格式文字 | `.doc` `.wps` | 调用目标机已有的 WPS/Office 本地转换为 DOCX 后解析 |
| 旧格式表格 | `.xls` `.et` | 调用目标机已有的 WPS/Office 本地转换为 XLSX 后解析 |

旧格式转换完全在本机通过 COM 完成；没有 WPS/Office 时仍可处理现代格式，旧格式任务会明确失败而不是产生伪成功。一次失败不影响其它文件。

### 内容、表格与搜索

- **真实结构**：识别真实标题树与源目录提示，保留原生表格、合并单元格、嵌套表、列表、图片、脚注和带类型的链接。
- **表格保真**：日期、前导零、数字精度、百分比、公式原文与缓存状态、隐藏工作表、合并跨度分别保存；不会把显示值当成可计算数字。
- **安全解析 HTML**：脚本不执行、不进正文与检索；远程图片不抓取；`javascript:` 等危险链接降级；整份资料仍可用时标 `partial` 并显示全部警告。
- **MHTML 单文件网页（0.2.3）**：保存下来的报销等网页无需联网解析；HTML 标题、正文、表格和内嵌图片进入同一套规范内容、索引与资产 API。缺失 `cid:` 图片或不支持的 SVG 等会标 `partial` 并给完整性警告；只含附件、没有 HTML 主文档时明确失败（`mhtml_no_html`）。
- **MHTML 装饰图过滤（0.2.4）**：按已确认的两套页面模板的结构识别页眉标题 Logo、右上角/评论/弹层头像、官方头像 Logo、标题小图标、`display:none` 隐藏副本，并通过同二进制资产把缺少类名的重复头像一并隐藏。被省略的图片仍保留资产与 `role=decorative` 元数据，正文图表不被隐藏副本误伤；Markdown 阅读投影、诊断预览与检索不出现装饰图/其 alt。旧 MHTML 重建一次即可应用。
- **按文件归组的搜索**：`group_by=document` 让一个文件成为一个父项，组内给出总命中数、可分页摘要和位置（标题路径 / 锚点 / 表格 / 行）。适合 Tabularium 这类“文件标题下的缩进摘要”阅读界面。
- **确定性定位**：规范内容有稳定块 ID、锚点和表格行坐标；大表行 API 支持 `cursor` 连续翻页，也支持 `start=<行号>` 直接跳到命中附近。
- **版本与生命周期**：同一来源的新版本保留旧版，资料内链接跟随目标最新版；支持从原始件重建、归档/恢复、移除；移除后旧地址返回 404/410。
- **离线与本地**：普通入库、搜索、表格和接口依靠 Python 标准库与 SQLite，不依赖外部数据库或云服务。

### 分析管理台

一个只负责运行分析的本地界面，不做日常阅读器：

- **运行**：拖放/选择文件上传，或扫描数据目录下的 `inbox/`；后台任务去重、排队、转换、索引。
- **终端队列**：处理中任务用深色终端行显示，含 `OK / WARN / RUN / FAIL / QUEUE`、ASCII 进度 `[######----] 62%`、`ALL / ACTIVE / FAILED` 过滤和 `[取消] / [重试]` 文本动作。
- **资料管理**：看版本、格式、状态、警告与内容统计；上传新版本、重建、归档/恢复、移除。
- **自检**：在隔离资料库里试跑 9 项，给出红/黄/绿结论，以及每一项的预期、实际、影响与下一步；报告只保存在本机。
- **接口**：展示实际 API 地址、版本、接入步骤与阅读规范，不泄露访问令牌。

## 下载与启动

### 便携版（推荐）

从 [Releases](https://github.com/zhangmengweimuscle/repertorium/releases/latest) 下载 `Repertorium-0.2.4-win64.zip`，解压后双击：

```text
Repertorium-0.2.4\Repertorium.exe
```

启动后会用系统浏览器打开管理台，只监听本机回环地址。默认数据目录是程序旁的 `repertorium-data/`；首次运行会自动创建。

**环境**

- Windows 10/11 x64；管理台使用本机 Chrome/Edge。
- 现代格式不需要安装任何额外运行时；便携 EXE 已包含 Python 解释器。
- 旧 `.doc/.wps/.xls/.et` 转换需要本机已安装 WPS 或 Microsoft Office。

**命令行参数**

```powershell
# 指定首选端口与数据目录（端口被占会自动向后找）
Repertorium.exe --port 7790 --data-dir D:\repertorium-data

# 不自动打开浏览器，适合作为后台服务
Repertorium.exe --data-dir D:\repertorium-data --no-browser

# 在隔离目录跑自检后退出
Repertorium.exe --selftest --data-dir D:\repertorium-selftest

# 退出已运行的实例
Repertorium.exe --quit --data-dir D:\repertorium-data
```

### 数据目录

所有运行数据都在所选数据目录内：`ingest.db`（含规范内容、索引和版本）、`originals/`、`assets/`、`inbox/`、`cache/`、`staging/`、`logs/`、`selftest/`。目录可以整体备份或移动，不会修改你的原始资料。

程序就绪后会原子写入 `runtime.json`，包含实际 `origin`、`api_base`、`version`、`pid` 和本次启动的随机访问令牌。**端口与令牌可能每次启动变化**，外部接入应读取发现文件，而不是写死。

### 单实例：再次手工点击不会另开端口（0.2.3）

- 同一个数据目录再次启动，只会打开已运行实例的页面，不会新建端口。
- **不带 `--data-dir` 的手工启动（双击 EXE）会复用当前用户已注册的任一健康实例**，包括 Tabularium 用自定义 `--data-dir` 自动拉起的样例实例；不会按程序旁的默认目录再起一个进程。
- 实例启动时在 `%LOCALAPPDATA%\Repertorium\instances.json` 只登记 `runtime.json` 的路径（不存令牌）；退出时注销，失效登记会在下次启动时清理。
- 复用预检发生在创建默认数据目录之前：复用时不会在 EXE 旁留下空的 `repertorium-data`。
- 只有显式使用**不同的** `--data-dir` 才会启动独立资料库实例（用于隔离测试/多库）。正常使用不要给第二个不同的数据目录。
- 实测：Tabularium 配置的样例实例以 `--data-dir repertorium-sample-data` 启动后，再执行无参数 `Repertorium.exe --no-browser`，约 1 秒返回 0；复用同一 PID/端口/令牌，进程列表仍只在一处监听 `127.0.0.1:7790`。

## 怎么退出

**关闭浏览器窗口不会停止 Repertorium 后台**：浏览器只是界面，服务需要继续在后台为 Tabularium 等本机客户端提供资料。这是正常的常驻服务行为。

新版有两种退出方式：

1. 点管理台右上角 **“退出服务”**，确认后后台停止、运行时文件被清理，页面显示“Repertorium 已退出”，此时可以关掉浏览器窗口。
2. 命令行退出对应实例：`Repertorium.exe --quit --data-dir "D:\path\to\repertorium-data"`。多个实例的数据目录彼此独立；`--data-dir` 要和目标实例一致。

任务执行中退出会中断未完成任务，下次启动可重试；建议等队列空闲再退出。

## 用 Tabularium 阅读

Tabularium 的“资料阅读（Repertorium）”是可选模块，默认关闭，由用户手工配置并启用。配置方式：

1. 启动 Repertorium，取得它的 `runtime.json` 路径（例如 `D:\repertorium-data\runtime.json`）。
2. 在 Tabularium 资料阅读设置里选择这个发现文件，并选择本机 `Repertorium.exe` 以便需要时按需拉起。
3. 测试连接成功后显式启用。Tabularium 的后端会代理令牌与图片，浏览器不需要也不应该直连 Repertorium。

接入字段、只读契约、阅读规范与 OpenAPI 见 [`docs/usage.md`](docs/usage.md) 与 [`repertorium/docs/openapi.json`](repertorium/docs/openapi.json)。Tabularium 侧实现见其仓库：[zhangmengweimuscle/tabularium](https://github.com/zhangmengweimuscle/tabularium)。

## 界面

| 资料管理 · 无卡片账簿表 | 自检 · 扁平结果条与检查清单 |
|---|---|
| ![资料管理](docs/screenshots/library.png) | ![自检](docs/screenshots/selftest.png) |

管理台只有四个工作页：**运行 / 资料管理 / 自检 / 接口**。为工程效率在设计上刻意做减法：暖纸背景、深绿主色、无卡片阴影、等宽技术标签，队列是唯一一块深色终端。

## 本机只读 API

除健康检查外，请求需带 `X-Token: <runtime.token>`（或 `Authorization: Bearer <token>`）。所有接口只在本机 `127.0.0.1` 上提供，令牌不会出现在 URL、日志或页面里。

| 方法 | 路径 | 用途 |
|---|---|---|
| `GET` | `/api/v1/health` | 存活、应用名与 API 版本（无令牌） |
| `GET` | `/api/v1/documents` | 资料目录与游标分页 |
| `GET` | `/api/v1/search?q=…&group_by=document&per_document=5` | **按文件归组**的命中与摘要 |
| `GET` | `/api/v1/documents/{id}/content?version=…` | 规范内容（权威结构、警告、表格引用、链接） |
| `GET` | `/api/v1/documents/{id}/markdown?version=…` | 供阅读器直接呈现的参考 Markdown 投影 |
| `GET` | `/api/v1/documents/{id}/outline?version=…` | 真实标题树 / 目录 |
| `GET` | `/api/v1/documents/{id}/tables?version=…` | 表格列表与合并、隐藏表等元数据 |
| `GET` | `/api/v1/tables/{table_id}/rows?cursor=…` | 表格行；大表可用 `start=<row_index>&limit=…` |
| `GET` | `/api/v1/assets/{asset_id}` | 经鉴权的图片/资源 |

示例：

```powershell
$rt = Get-Content .\repertorium-data\runtime.json -Raw -Encoding UTF8 | ConvertFrom-Json
$headers = @{ 'X-Token' = $rt.token }

# 一个文件一个结果组
Invoke-RestMethod "$($rt.origin)/api/v1/search?q=结算&group_by=document&per_document=3&limit=20" -Headers $headers

# 打开某个命中版本
Invoke-RestMethod "$($rt.origin)/api/v1/documents/$docId/content?version=$versionId" -Headers $headers
```

搜索支持空白分隔的 AND、引号短语与中文子串；`group_by=document` 返回的每组有 `match_count`、`shown_match_count`、`has_more_matches` 与 `matches[]`，每个命中带有定位信息。低层 `items` 逐条模式仅供工具使用，阅读端应使用分组模式。完整错误码与字段见 [OpenAPI](repertorium/docs/openapi.json)。

## 架构与目录

```text
repertorium_app.py              便携 EXE 入口
repertorium/
  main.py / server.py           启动、HTTP 服务、鉴权、管理 API、只读代理
  ingest.py / store.py          任务队列、去重/版本、原子发布、SQLite
  indexing.py                   FTS 与按文件归组检索
  parse_*.py                     DOCX / XLSX / HTML / 纯文本解析
  parser_common.py / links.py   稳定块 ID、锚点、目录、类型化链接
  render.py                     Markdown 投影与诊断预览
  officeconv.py                 WPS/Office 本地旧格式转换
  selftest.py / fixtures.py     隔离自检与内置夹具
  web/                          无构建步骤的前端（HTML/CSS/JS）
  docs/openapi.json             只读 API 契约
tools/                          打包与图标生成
tests/                          自检回归、大表、样例与真实浏览器 UI 测试
sample-corpus/                  12 份可直接入库的合成样例（含 MHTML 网页归档）
docs/                           使用说明与截图
```

**设计原则**

- 规范内容是唯一权威来源；参考 Markdown 和诊断预览只是投影。
- 解析、阅读搜索、表格查看通过只读 API 解耦；Tabularium 不复制解析代码，也不直接读 SQLite。
- 任务成功/部分成功/失败是三种不同状态；`partial` 资料始终带可定位的警告。
- 服务只绑定回环；令牌存在仅当前用户可读的运行时文件里，管理台不展示。

## 开发与测试

**直接运行源码**（Python 3.11，Windows）：

```powershell
python -m repertorium --port 7790 --data-dir .repertorium-dev-data --no-browser
python -X utf8 -m repertorium --selftest --data-dir .repertorium-selftest
```

运行时只用 Python 标准库；开发/打包额外需要：

```powershell
python -m pip install -r requirements-dev.txt
powershell -NoProfile -ExecutionPolicy Bypass -File tools\build_repertorium.ps1
```

构建输出在 `build\repertorium-release\Repertorium.exe`，程序文件体积上限为 10,000,000 字节。

**回归资产**

- `python -X utf8 -m repertorium --selftest --data-dir <隔离目录>`：9 项本地自检（旧格式、原生表、公式/隐藏表、HTML/MHTML 安全与内嵌图片、分组搜索、API 鉴权与分页、版本生命周期等）。
- `tests/large_check.py`：生成 100,051 行 × 4 列的大表并验证入库、翻页、搜索与 `start` 定位。
- `tests/mhtml_check.py`：MHTML 专项回归——真实 Chrome `Page.captureSnapshot` 输出、GB18030 MIME 字符集、缺失 `cid:`、SVG 安全降级、无 HTML 失败；0.2.4 起还覆盖两套模板的 7 个装饰图签名、隐藏副本不传播到同二进制的可见正文图。
- `tests/single_instance_check.py`：验证自定义数据目录实例启动后，手工无参数启动复用同一运行时；可用 `REPERTORIUM_EXE=<便携 EXE>` 对打包产物运行。
- `tests/make_sample_corpus.py`：从内置夹具生成 `sample-corpus/` 的 12 份业务化样例（含 `报销网页归档样例.mhtml`）。
- `tests/archive_sample_data.py`：通过正式 `POST /api/admin/inbox/scan` 归档样例并核对分组检索。
- `tests/ui_smoke.mjs` / `tests/ui_exit_smoke.mjs`：用 Node.js 22+ 和 Chrome CDP 跑真实界面、上传、队列、自检、接口页与退出按钮。测试前启动隔离实例并把 `CDP_URL`、`REPERTORIUM_UI_DATA`、`REPERTORIUM_UI_OUT` 指过去。

最近一次 Windows 10 x64 验收：最终 0.2.4 EXE 自检 **9 通过 / 0 失败 / 0 阻塞**，真实无头 Chrome 界面回归 **0 错误**（含真实 Chrome MHTML 上传/入库）；装饰图模板夹具 7 个装饰节点被省略、1 张正文图保留、搜索不命中装饰 alt；单实例复用实测不新增监听端口。完整说明见 [`docs/usage.md`](docs/usage.md)。

## 隐私与安全

- 服务只监听 `127.0.0.1`；不需要账号、云服务或外部网络。
- 数据目录和 `runtime.json` 默认仅当前 Windows 用户可读写。**不要把 `runtime.json`、`repertorium-data/` 或日志提交到 Git**；本仓库的 `.gitignore` 已忽略这些本地运行产物。
- 所有管理操作需要本机启动时生成的随机令牌；只读 API 除 `/api/v1/health` 外均需要令牌。
- HTML 解析不执行脚本、不加载远程图片；文档中危险链接只降级为文字，不自动打开。
- MHTML 只解析已随文件保存的正文与内嵌栅格图片；不执行脚本、不加载远程资源，SVG 等不支持的内嵌图只降级为带警告的占位。
- 自检报告与诊断预览只保存在本机，不自动上传。

## 已知边界

- 不还原 Office 的精确版式（字体、颜色、页边距、分页、页眉页脚布局）；图表不还原数据，批注只报告。
- 不重算公式；无缓存公式显示原文并标“未计算”；共享公式从属格仅保留共享标记与缓存状态。
- Markdown 源文件里的图片不随文件导入，保留替代文字并标 `partial`；扫描 PDF/OCR、PPT/DPS、宏执行不在范围。
- MHTML 不还原原网页 CSS 布局/交互，也不执行脚本；仅提取结构化正文、表格与支持的内嵌栅格图。页面由脚本动态生成的部分可能缺失并标 `partial`。
- MHTML 装饰图识别按已确认的两套页面模板的结构签名实现；其它站点若使用完全不同的组件类名可能需要扩展规则。识别只影响默认阅读投影，原始 MHTML、图片资产和内容节点（若保留在块中）仍可追溯。
- 阅读端的常驻索引/目录、按文件缩进搜索、阅读现场持久化、`Ctrl+F` 本文档查找等由 Tabularium 实现；本仓库只提供分析入库和接口。
- 只读本机回环，不适用于跨主机共享、多用户权限或磁盘加密场景。

完整边界、退出细节、表格/链接规范和接入步骤见 [`docs/usage.md`](docs/usage.md)。

## 许可证

[MIT](LICENSE) © 2026 zhangmengweimuscle

Repertorium 与 Tabularium 同属一个命名家族：**Repertorium 记账，Tabularium 阅读。**
