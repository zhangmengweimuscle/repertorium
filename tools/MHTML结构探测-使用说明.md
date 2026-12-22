# MHTML 图片结构探测工具 · 使用说明

用途：给 Repertorium 的“方案 A：识别页眉 Logo / 头像 / 图标等装饰图”收集真实 MHTML 的结构线索。  
特点：**单文件、离线、只读、标准库脚本**；不执行脚本、不联网、不改 MHTML、不导出正文或图片原始数据。

## 最简单用法（Windows，无需安装 Python）

1. 解压整个 `MHTML结构探测工具.zip`。
2. 双击 `MhtmlProbe.exe`，出现黑底命令行窗口。
3. 把目标 `.mhtml` / `.mht` 文件直接拖进窗口（路径会自动粘贴），按 Enter。
4. 等待报告输出完毕，出现 `探测完成。按 Enter 键关闭...` 时先**不要关闭**，截图或保存日志。
5. 把生成的 `.txt` 日志（最好连同同名 `.json`）发给我；如果只能发图片，把窗口里的 `[1]` 到 `[4]` 报告拍清楚即可。

也可以把 `.mhtml` 直接拖到 `MhtmlProbe.exe` 图标上运行。

日志默认保存在：
- 当前命令行窗口所在目录（通常是解压目录）中的 `mhtml_probe_<文件名>_<时间>.txt`
- 同名 `.json`

窗口最后会打印实际保存位置；也会自动尝试桌面等可写目录。

## 有 Python 时的用法

```powershell
python -X utf8 mhtml_probe.py "D:\path\your.mhtml" --no-pause
```

或直接：

```powershell
python -X utf8 mhtml_probe.py "D:\path\your.mhtml" --out-dir "D:\probe-log"
```

多文件：把文件或目录作为参数传给脚本；目录会自动寻找其中的 `.mht/.mhtml`。

## 探测内容

- **MIME 部件**：HTML 主文档、字符集、图片部件数量与类型。
- **DOM 结构**：每个 `<img>` 的祖先链（tag / id / class / role）、是否位于 `header/nav/footer/aside/main/article/figure`、是否位于链接内、链接去向类别（home/profile/nav/anchor/other）。
- **图片属性**：`alt`、`title`、`class`、`id`、HTML 宽高、内联 style 中的宽高/定位/隐藏、实际图片像素尺寸。
- **图片来源**：`cid:` 内嵌、`Content-Location` / URL 匹配的内嵌资源、data URI、未解析远程/相对路径；以及同来源/同二进制重复次数。
- **CSS 线索**：`<style>`、MHTML 中的 text/css 部件、`position: fixed/absolute/sticky`、`display:none`、`visibility:hidden`、`float`、宽高规则；对图片及其祖先的 class/id 做 token 级近似匹配（不是浏览器级层叠计算）。
- **方案 A 启发式预览**：把每张图归为 `LIKELY_DECORATIVE`（大概率装饰，建议默认隐藏）、`LIKELY_CONTENT`（大概率正文，保留）或 `UNCERTAIN`（需要判断），并列出每一项加减分证据。它只是校准用预览，不是最终分类。

## 报告中每组图片怎么看

```text
[G01] 大概率装饰（方案A默认隐藏） | 同结构 x1 | 得分 装饰=11 正文=1
    显示尺寸=16x16 (attr) | 原图像素=16x16 | 类型=image/png | 大小=77B | 来源=embedded | 重复=来源x1/二进制x1
    alt='页脚装饰图标' | title='' | class='icon' | id='' | aria-hidden=''
    来源: cid:footer@example.invalid
    位置: html > body > footer.site-footer > img.icon
    位置语义: landmark=footer
    命中的CSS: .site-footer .icon { width:16px; height:16px }
    证据: 位于 footer [+3] ; 图片语义关键词: icon,图标,装饰 [+3] ; 小图 16x16 [+3] ...
```

我最需要你原文件里的 `[3] 图片统计与启发式预览` 和 `[4] 按结构分组的图片`。为了保证规则不误伤正文，请尽量发一份有代表性的原始 MHTML；如果你已经能区分“哪些图是装饰、哪些图是正文”，也可以直接告诉我：“G01/G03 应隐藏，G05 应保留”。

## 安全说明

- 只读输入文件，不修改原件，不写回 MHTML。
- 不访问网络，不执行 HTML 脚本，不启动浏览器。
- 日志不包含正文段落、不包含图片二进制；只包含结构、标签属性（`alt/title/class/id/href` 路径）和图片尺寸/哈希摘要。
- 探测完全离线；结束程序即可，不安装服务、不留后台进程。
