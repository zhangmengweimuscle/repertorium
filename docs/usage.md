# Repertorium 分析台 使用与接入说明

版本：0.2.4  
目标环境：Windows 10/11 x64、Chrome/Edge、离线环境；旧格式转换使用目标机已有的 WPS/Office。

> **Repertorium** 取拉丁语“索引、目录、汇编”之意，与 **Tabularium**（档案台）同属一个命名家族。深棕圆角底、米白纸页与橙色点睛的图标也沿用 Tabularium 的视觉语言：三条索引条目加一枚发现/检索的透镜（reperire，找到）。
>
> 分工：**Repertorium 以运行分析为主**（导入、解析、建索引、队列、资料管理、自检、接口），不设日常阅读/搜索界面；**Tabularium** 是写 SQL/脚本的主程序，也是可选的“资料阅读”接入方。本文件只说明分析台与接口；Tabularium 的完整源码见 [zhangmengweimuscle/tabularium](https://github.com/zhangmengweimuscle/tabularium)。

## 1. 启动与数据

- 双击 `Repertorium.exe`。默认数据目录是程序旁的 `repertorium-data/`，不写入 Tabularium 的 `data/`。
- 可选参数：`--port 7790` 指定首选端口（被占自动向后找），`--data-dir D:\path` 指定数据目录，`--no-browser` 不自动开窗，`--quit` 退出已运行实例，`--selftest` 只运行自检后退出。
- 状态都在数据目录下：`ingest.db`（含索引）、`originals/`、`assets/`、`inbox/`、`cache/`、`staging/`、`logs/`、`selftest/`。`runtime.json` 写出实际端口、API 地址、版本和访问令牌；重启后端口/令牌可变，接入方需重新读取。
- 只监听 `127.0.0.1`，不要求联网。数据目录和令牌文件默认只允许当前 Windows 用户访问。旧版本的 `INGESTARIUM_DATA_DIR` 环境变量仍可作为兼容别名读取。
- **单实例与手工启动复用（0.2.3）**：同一数据目录重复启动会打开已运行实例的页面，不开新端口。**不带 `--data-dir` 的手工启动（例如双击 `Repertorium.exe`）会优先复用当前用户已注册的任一健康实例**，包括 Tabularium 用自定义 `--data-dir` 自动拉起的实例；不会为默认目录另起进程。注册表只保存 `runtime.json` 的路径（`%LOCALAPPDATA%\Repertorium\instances.json`），不保存令牌。只有显式使用**不同的** `--data-dir` 才会建立独立资料库实例（供隔离测试或多库；普通使用不要这样做）。

### 如何退出 Repertorium

- **推荐：点管理台右上角“退出服务”**。确认后后台服务会停止并显示“Repertorium 已退出”，浏览器窗口可手动关闭。**只关闭 Chrome/Edge 窗口不会停止后台服务**（它是本机常驻服务，方便 Tabularium 随时读取资料库），这是正常行为，不是卡住。
- 命令行退出已运行实例：`Repertorium.exe --quit --data-dir "D:\path\to\repertorium-data"`。`--data-dir` 必须和要退出的实例一致；不写时退出的只是程序旁默认 `repertorium-data` 的实例。
- 有多个实例（不同数据目录）时，每个实例独立；可分别从各自管理台“退出服务”或用对应 `--data-dir` 的 `--quit`。任务执行中退出会中断未完成任务，下次启动会标为 interrupted 可重试，建议先等队列空闲。
- 如果退出按钮无响应/旧版本没有按钮，可在任务管理器结束该数据目录对应的 `Repertorium.exe`；不要结束其他数据目录或 Tabularium 的进程。

## 2. 运行分析（管理台）

管理台采用扁平账簿式布局（细线/留白代替卡片与阴影，等宽编号与操作），只有四个工作页，够用为先，不承担阅读器：

1. **运行**：收件/拖放上传；**处理队列为深色终端风格**——命令行、等宽任务日志、`OK/WARN/RUN/FAIL/QUEUE`、ASCII 进度条 `[######----] 62%`、文本动作 `[取消]/[重试]`、ALL/ACTIVE/FAILED 过滤；资料统计改为账簿栏。支持 `.doc .docx .wps .xls .xlsx .et .csv .html .htm .mht .mhtml .txt .md`。
2. **资料管理**：看版本、格式、状态、警告；上传新版本、从原始件重建、归档/恢复、移除。没有“试读”按钮。
3. **自检**：隔离试跑 + 红/黄/绿结论 + 每项预期/实际/影响/下一步；记录只在本机。
4. **接口**：运行地址、版本、阅读规范、接入步骤与分组搜索接口说明；不展示令牌。

也可把文件复制到数据目录的 `inbox/`，点“扫描收件目录”。扫描会复制一份到暂存区，不改写原文件。同一内容只入库一次；同一收件相对路径修改后重新扫描生成同一文档的新版本，旧版保留。HTML 引用的本地图片只有在本机收件目录内、随文件一起存在时才读取；远程图片不抓取。直接上传的 HTML 中的本地相对图片不会自动成组。

旧 `.doc/.wps` 由本机 WPS/Office 转 DOCX 再解析，旧 `.xls/.et` 转 XLSX；转换失败保留原因，不产生伪成功。一个文件失败不影响其他文件。

**MHTML 网页归档（`.mht/.mhtml`，0.2.3）**：按 MIME `multipart/related` 解析，取 HTML 主文档；支持 quoted-printable、base64 与 MIME 头部声明的字符集（含 GBK/GB18030），不要求 HTML 内重复写 `<meta charset>`。`cid:` 或 `Content-Location` 引用的内嵌 PNG/JPEG/GIF/WebP/BMP 会作为本地资产入库，正文和表格可检索、图片可取回。脚本不执行，远程图片仍不联网；缺失内嵌图、SVG 等不支持类型会明确警告并标为部分可用，不会伪装成功。只含附件、没有 HTML 主文档的归档会以 `mhtml_no_html` 失败。

**MHTML 装饰图过滤（0.2.4，针对已确认的两套页面模板）**：在 MHTML 的 HTML 结构上追加装饰图识别，命中的图片节点带 `role="decorative"` 与 `role_reason`，参考 Markdown/诊断预览默认省略它们、检索不收录其 `alt`；图片资产仍保存，`stats.decorative_images` 记录省略数量（`stats.images` 只计保留的正文图）。规则包括：祖先 `globalHeader`/`indexHeader` 页眉里的标题 Logo 与右上角头像；`ant-avatar`、`avatarPopover`、`comment-info` 头像容器或带 `avatar`/头像语义的图片；祖先内联 `display:none`/`visibility:hidden`/`opacity:0` 的隐藏副本；模板 B `#answer_all_question_header` 小标题图标；评论区文件名以 `avatar`/`official`/`logo` 开头的头像/官方 Logo。只对头像/Logo/页眉等语义明确的装饰图做**同二进制传播**，不把隐藏副本的判定传播给可见正文图。旧版本已入库的 MHTML 需在资料管理点一次“重建”应用新的投影/检索。

## 3. 给阅读端的两种结果

- **规范内容（权威）**：有序块、带类型行内片段、表格引用、稳定块 ID/锚点、真实标题树、带类型的链接、状态与警告。`GET /api/v1/documents/{id}/content`。
- **参考 Markdown 投影**：由同一份规范内容生成，供 Tabularium 直接呈现或对照实现；不是主数据。表格完整值与坐标走表格接口。
- 参考 Markdown 遵循阅读规范：`partial` 警告前置；显式 `<a id="…"></a>` 锚点仅由渲染器生成；合并格左上写值并加 `〔合N〕`，表下给原始范围；宽表保留“原行号”列；长表每 200 数据行分片并重报表头；源自动目录不重复入正文。
- **本地文档链接协议**：参考 Markdown 用 `repertorium://document/{document_id}?version={version_id}&anchor={anchor}`，Tabularium 要把它变成应用内打开目标文档的动作，不能交给外网浏览器。未解析链接只剩标签和原因，不暴露本机绝对路径。
- 图片地址为 `/api/v1/assets/{asset_id}`，取二进制要带令牌。

## 4. Tabularium 接入 API 要点

1. 读取 `runtime.json` 的 `origin`、`api_base`、`api_version`、`token`；每次启动重新读取，不写死端口/令牌。Tabularium 中该接入默认关闭，手动配置后才用。
2. 除 `/api/v1/health` 外带 `X-Token: <token>`（也接受 `Authorization: Bearer <token>`）。令牌不放 URL/日志。
3. 资料目录 `GET /api/v1/documents?limit=20&cursor=…`，可按 `format`、`status` 筛。
4. **阅读端搜索必须用按文件归集模式**：

```text
GET /api/v1/search?q=金额&group_by=document&per_document=5&limit=20&cursor=…
```

返回 `groups[]`，一个文档一组：`filename`（原始文件名，父项）、`title`、`document_id`、`version_id`、`format`、`status`、`match_count`（该文件总命中数）、`shown_match_count`、`has_more_matches`、`matches[]`（最多 `per_document` 条：`kind`、`label`、`locator`、`snippet`、`matched_terms`）。分页按文件组，不按零散命中条。默认 `per_document=5`，范围 1–20；`limit` 1–100。`q` 支持空白分隔 AND 与引号短语，中文按实际文字子串匹配。省略 `group_by` 或 `group_by=hit` 得到逐条 `items` 的低层响应，供工具/兼容测试，不应用于阅读结果页。

5. 打开命中：`GET /api/v1/documents/{document_id}/content?version={version_id}` 自渲染，或 `…/markdown?version=…` 用参考投影。目录 `…/outline`。
6. 表格：`…/tables?version=` → `GET /api/v1/tables/{table_id}` → `GET /api/v1/tables/{table_id}/rows?cursor=&limit=`。从搜索定位到巨大表格时可直接用 `rows?start={row_index}&limit=…`（不能与 cursor 同用）取命中行附近的一页，再用返回的 `next_cursor` 续翻。数字/日期机器值保留精度并与展示值分开；`display` 不做计算。合并范围、隐藏表在元数据里。
7. 图片：`GET /api/v1/assets/{asset_id}`。

完整字段/错误/分页见 [OpenAPI](../repertorium/docs/openapi.json)；运行地址为 `http://127.0.0.1:{port}/api/v1`。错误形状：

```json
{"error":{"code":"invalid_argument","message":"可读说明","request_id":"req_…"}}
```

接口只读：无导入、删除、任务控制、任意 SQL 或任意路径读取。`partial` 必须带警告显示；移除/失效返回 404/410；归档默认查询不可见。

## 5. 自检与验收

管理台“自检”在隔离库试跑 9 项（T06 现包含**按文件归组的搜索**和跨段多关键词）：DOC 原生表/嵌套/合并/真实目录/本地链接/脚注/图片；XLSX 日期/精度/公式缓存/隐藏表；HTML 安全降级；中文搜索与定位；API 鉴权、只读、分页；版本重建归档移除；参考预览的阅读规范诊断。含本机 WPS/Office 的旧格式检查可能需几十秒。

结论只有“可以投入使用 / 有限可用 / 暂不能投入”；Tabularium 最终阅读界面单列“待外部验收”。自检记录只写本机 `selftest/last_report.json`、`last_report.md`，没有上传/发送按钮，也不依赖回传。

## 6. 已知边界（0.2.4）

- 不还原 Office 版式（字体、颜色、页边距、分页、页眉页脚布局）；文本框/页眉页脚/脚注作独立提示块，批注只报告，图表不还原数据。
- HTML 只静态解析，不执行脚本；动态内容缺失时标 partial；远程图片只保留替代文字/提示。
- 不重算公式；无缓存公式显示原文并标“未计算”；共享公式跟随格仅保留共享标记与缓存状态。
- Markdown 源文件里的图片不随文件导入，保留替代文字并标 partial。扫描 PDF/OCR、PPT/DPS、宏执行不在范围。
- 只读本机回环；不做跨主机、多用户权限、磁盘加密。数据大小不设与 10 MB 挂钩的截断，受磁盘与可配置资源阈值限制；诊断预览每表默认最多展示前 1000 行并明确提示，完整数据走 API。
- 只有参考预览用于自检/诊断，不是日常阅读界面；阅读索引常驻、缩进分组结果、持久化与快捷键由 Tabularium 资料阅读模式实现。

## 7. 开发、验证与打包

```powershell
python -m repertorium --data-dir .repertorium-dev-data --no-browser
python -X utf8 -m repertorium --selftest --data-dir .repertorium-dev-data
powershell -ExecutionPolicy Bypass -File tools\build_repertorium.ps1
```

打包用 `repertorium/repertorium.spec`，带入 `web/`、`tools/`、`fixtures/`。目标程序体积上限 **10,000,000 字节**（全部程序文件落盘大小，资料/索引/日志/备份不计）。源码入口 `repertorium_app.py`。

主要模块：`parse_docx.py`、`parse_xlsx.py`、`parse_html.py`、`parse_mhtml.py`、`parse_plain.py`（格式解析）；`parser_common.py`、`links.py`（稳定 ID、锚点、目录、类型化链接）；`store.py`、`indexing.py`（SQLite、版本、表格、检索索引与按文件分组）；`ingest.py`（队列、去重/版本、原子发布、重建、取消/重试）；`render.py`（参考 Markdown 与诊断 HTML）；`server.py`、`main.py`（本机 HTTP、鉴权、管理台、启动）；`selftest.py`、`fixtures.py`（隔离自检）。
