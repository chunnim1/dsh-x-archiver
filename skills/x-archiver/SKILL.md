---
name: x-archiver
description: 下载 X（推特/Twitter）某个博主的全部推文文字，以及推文里的原图、原视频/动图，统一存到 G:\推特。推文写入"<博主名>推文.TXT"（按时间正序、每条间隔两行），媒体按 twitter-media-downloader 油猴脚本的命名规则存原图原视频，重复执行不重复存，任务结束后自动删除重复文件并清空回收站。
whenToUse: 用户说"下载这个博主的推文/图片/视频"、"把 XX 的推文和媒体存到 G:\推特"、"存档这个 X 博主的全部内容"、或给出一个 X/Twitter 博主主页链接/handle 要求保存其推文与图片视频时使用。用户点击本 skill 后一般会再给一个 handle（如 @ria_reigns）或主页 URL。
---

# X 博主推文 + 媒体存档（x-archiver）

目标：把某个 X 博主的**全部推文文字**（按时间正序、无重复）和推文里的**原图、原视频/动图**完整存到 `G:\推特`，规则对齐油猴脚本 [twitter-media-downloader](https://greasyfork.org/zh-CN/scripts/529453-twitter-x-media-downloader)，并做到重复执行零重复、任务结束自动清理重复文件。

## 一、先检查本地工具链（缺什么装什么）

依次确认，不可用就先装，装不上就停下并告知用户：

1. **Firefox 已登录 x.com**（唯一硬前提）：打开 `https://x.com` 确认是登录状态。本 skill 依赖 Firefox 默认 profile 里的登录 cookie（auth_token），没有登录就无法抓取完整时间线。
2. `python -c "import selenium; print('ok')"` —— 没有则装。**本机注意**：`python` 命令可能指向一个 --user 被禁用的解释器（`--user` 装 selenium 会报 `User site-packages are disabled`）。此时改用系统 Python 3.12（selenium 已装好 4.x）：
   `& "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe" -m pip install --user selenium`
   装完用 `& "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe" -c "import selenium; print('ok')"` 验证。
3. geckodriver：`%USERPROFILE%\.local\bin\geckodriver.exe`。没有则从
   `https://github.com/mozilla/geckodriver/releases/download/v0.36.0/geckodriver-v0.36.0-win64.zip`
   下载解压到该目录。
4. `G:\推特` 目录需存在（脚本会自动创建）。

> 脚本除 selenium 外只用 Python 标准库，换机器后同样只需装 selenium + geckodriver。

## 二、怎么执行

拿到博主 handle（主页 `https://x.com/<handle>` 里的 `<handle>`，去掉 `@` 和首尾空格），然后调用脚本：

```
python "C:\Users\Admin\.dsh\skills\x-archiver\scripts\x_archive.py" <handle>
```
一次多个博主（空格分隔，最后统一清一次重复文件+回收站）：
```
python "C:\Users\Admin\.dsh\skills\x-archiver\scripts\x_archive.py" <handle1> <handle2> <handle3>
```

> **本机用哪个 python**：`python` 若报 `No module named 'selenium'`，就改用系统 Python 3.12（selenium 装在那里）：
> `& "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe" "C:\Users\Admin\.dsh\skills\x-archiver\scripts\x_archive.py" <handle>`
> 判断方法：先跑 `python -c "import selenium"`，能通过就用 `python`，否则用上面的 3.12 完整路径。

换机后以注入的 skill_resources 基目录为准，脚本在 `<基目录>\scripts\x_archive.py`。

常用参数：

| 命令 | 作用 |
|---|---|
| `python x_archive.py <handle>` | 完整流程：抓时间线 → 抓详情 → 下原图原视频 → 写 TXT → 去重 → 清理重复文件+清回收站 |
| `python x_archive.py <handle> --limit 50` | 只抓最近 50 条（先小规模验证） |
| `python x_archive.py <handle> --dedup-only` | 只做去重排查 + 删 (N) 重复文件 + 清回收站 |
| `python x_archive.py <handle> --no-clean` | 抓取下载，但不删重复文件、不清回收站 |
| `python x_archive.py <handle1> <handle2> ...` | 批量：依次处理多个博主，最后统一清一次重复文件+回收站 |

脚本会打印每一步进度；结束时报告「抓到新推文 N 条、新下载媒体 M 个、删除 K 个 (N) 重复文件」。

**执行顺序要求**：动手前先确认 `G:\推特` 下该博主的 `*.推文.TXT` 是否已存在（这是用户明确要求的"先检索 TXT 状态"）。脚本靠 `G:\推特\.archive_manifest.json` 记录已处理过的推文，重复执行不会重复存；即使历史 TXT 里不慎混入重复，`--dedup-only` 也会排查删除。

## 三、脚本做了什么（规则说明，供核对）

### 1. 抓取
- 用 headless Firefox（复用已登录 x.com 的 profile）滚动博主主页，收集时间线上全部 `/status/<id>`。
- 对每个 status_id 调 X 的 GraphQL `TweetResultByRestId`（queryId `2ICDjqPd81tulZcYrtpTuQ`），拿到**全文 full_text、绝对发布时间 created_at、显示名 name、handle screen_name、媒体清单**。
- 只收当前博主的推文（`screen_name` 与 handle 一致的）；转推（retweet，作者是别人）跳过。
- 媒体字段取 `legacy.extended_entities.media`（缺则退 `legacy.entities.media`）。

### 2. 下载媒体（原图 / 原视频 / 原动图）
完全对齐油猴脚本规则：
- **原图**：`media_url_https + ':orig'`（不会拿到压缩缩略图）。
- **原视频/动图**：`video_info.variants` 里 `content_type == 'video/mp4'` 的条目，按 `bitrate` 降序取**最高码率**那条（即原始清晰度，不是预览低清版）。
- 媒体类型 `animated_gif` 归一为 `gif`（`type.replace('animated_', '')`）。
- 引用推文（quote）里的媒体**默认不下载**（那是别人发的内容）；如确需，改脚本里对应逻辑或人工补下。

### 3. 命名（与油猴脚本默认模板一致）
```
twitter_{显示名}(@{handle})_{发布时间UTC}_{status_id}_{类型}[(-序号)].{扩展名}
```
- 发布时间 UTC 格式 `YYYYMMDD-hhmmss`；类型 `photo` / `video` / `gif`；扩展名取自媒体 URL（图片 `.jpg/.png`，视频 `.mp4`）。
- **多图推文**在扩展名前加 `-0`、`-1`、`-2`…（单图不加）。
- 显示名/handle 里的 Windows 非法字符（`\ / : * ? " < > |`）替换为全角，零宽字符删除，emoji 保留。
- 例：`twitter_Ria Reigns 👸🏻(@ria_reigns)_20261120-054709_2123654361075118450_video.mp4`。

### 4. TXT（推文文字）
- 文件名：`G:\推特\<博主显示名>推文.TXT`（显示名清洗非法字符后使用；取不到就用 handle）。
- 内容格式（每条）：
  ```
  <发推时间 YYYY-MM-DD HH:MM:SS>   ← 博主发这条推文的时间，转成中国时区（不是下载时间）
  （空行）
  <推文正文>
  （空行）
  （空行）
  ```
  即「开头是时间、下一行是正文、每条推文之间隔两行」。正文保留 X 原文换行与 emoji/@/# 文本。
- **按时间正序排列**（旧→新）。整个 TXT 每次由脚本重写（从 manifest 取该博主全部推文排序后输出），保证始终有序、无重复。时间一律来自推文自身的 `created_at`（博主发推时间），与何时下载无关。

### 5. 去重（重复执行不重复存）
- 去重主键是 **status_id**（推文唯一 ID），记录在 `G:\推特\.archive_manifest.json`：
  - `tweets`：status_id → {handle, name, created_at, text, media}
  - `media_urls`：媒体 URL → 已存文件名
- 重复执行时，已存在于 manifest 的 status_id 直接跳过（不再写入 TXT）。
- 媒体去重双层：① 目标文件名已存在则跳过；② 同一媒体 URL 已记录则跳过（覆盖"同一张图被多条推文引用"的情形）。
- 兜底排查：`dedup_tweets` 会再按「created_at + text」完全匹配删掉重复项，写 TXT 前执行一次。

### 6. 清理重复文件 + 清空回收站（任务结束自动执行）
- 递归扫描 `G:\推特`，删除所有文件名形如 `xxx(N).ext` 的重复文件——**仅当去掉 `(N)` 后的同名文件存在时**才删（确认是重复下载产物，如 `video(1).mp4`、`photo(1).jpg`、`photo-0.jpg(1).zip`），不误删合法文件名。
- 删除为永久删除（`os.unlink`），随后执行 `Clear-RecycleBin -Force` 清空回收站。
- ⚠️ **清空回收站是全盘操作**（清掉回收站里所有内容），这是用户明确要求的，务必在任务最后执行，且执行前在回复里提示用户一次。

## 四、执行完如何汇报

向用户报告（中文）：
1. 博主 handle 与显示名；
2. 抓到的新推文条数、新下载媒体个数；
3. `*.推文.TXT` 的完整路径与总条数；
4. 删除了几个 `(N)` 重复文件、是否已清空回收站；
5. 任何失败项（某条推文 GraphQL 失败 / 某媒体下载失败）单独列出。

## 五、本 skill 相对用户原始需求做的完善（供其他模型理解设计决策）

1. **媒体存放位置**：用户只说"存在 G:\推特"且现状就是所有媒体平铺在 `G:\推特` 根目录，故媒体**平铺根目录**（文件名已含博主 handle 天然区分），TXT 放 `G:\推特\<博主名>推文.TXT`。
2. **TXT 时间**：TXT 开头的时间是**博主发推文的时间**（`created_at` 转成中国时区 Asia/Shanghai），绝不是下载时间；文件名里的时间戳仍按油猴脚本用 UTC。时间缺失/解析失败时记为 `1970-01-01 08:00:00` 占位，绝不拿下载时间冒充。
3. **去重主键**：用户要求"重复执行不重复存"但 TXT 格式里没有 ID 位，故引入隐藏的 `G:\推特\.archive_manifest.json` 记录 status_id 与媒体 URL，作为权威去重依据，不影响 TXT 的可见格式。
4. **转推与引用**：转推（作者是别人）跳过；引用推文（quote）里的媒体默认不下载，避免把别人的内容存进该博主目录。
5. **"音频"**：X 推文媒体实际只有 photo / video / animated_gif 三类（视频自带完整音轨），故按这三类处理；用户说的"原音频"由"最高码率完整 mp4"保证（不是半截/低清）。
6. **长文完整文本**：超过 280 字的推文，X 的 `full_text` 会被截断（末尾带省略），完整正文在 `note_tweet.note_tweet_results.result.text`；脚本优先取 note_tweet 的完整文本，避免存成半截。
7. **增量抓取**：重复执行时，时间线滚到「已存档的旧推文区」（连续两轮新增 id 全是旧推文）就提前停止，不再每次全量翻到底，大幅提速；置顶的旧推文只算一轮命中、不会误停。
