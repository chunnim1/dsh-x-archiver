# dsh-x-archiver

一个 [DeepSeek Harness](https://github.com/deepseek-ai/dsh) 的 bundle 插件，内置 **x-archiver** skill：把某个 X（Twitter）博主的**全部推文文字**和推文里的**原图、原视频/动图**，按 [twitter-media-downloader](https://greasyfork.org/zh-CN/scripts/529453-twitter-x-media-downloader) 油猴脚本的规则存到 `G:\推特`。

## 安装

在 DSH 插件市场（dsh-market）里搜索 `dsh-x-archiver` 安装，或手动：

```bash
dsh plugin install github:<owner>/dsh-x-archiver
```

安装后 DSH 会自动加载 `skills/x-archiver/SKILL.md`，用自然语言说「下载这个 X 博主的推文和图片视频」即可触发。

## 功能

- 抓取博主时间线上的全部推文（全文、绝对发布时间、显示名/handle），跳过转推，优先取长文 `note_tweet` 完整正文。
- 下载**原图**（`media_url_https + ':orig'`）和**原视频/动图**（`video_info.variants` 里最高码率 mp4，不是低清预览）。
- 按油猴脚本默认模板命名：`twitter_{显示名}(@{handle})_{UTC时间}_{status_id}_{类型}[(-序号)].{扩展名}`。
- 把推文按时间正序写入 `G:\推特\<博主名>推文.TXT`，每条间隔两行（第一行是发推时间，下一行是正文）。
- 靠 `G:\推特\.archive_manifest.json` 按 `status_id` 和媒体 URL 去重，重复执行不会重复存。
- 任务结束自动删除 `xxx(1).ext` 这类重复下载文件，并清空回收站（可用 `--no-clean` 关闭）。

## 使用前提

- Windows + Firefox（默认 profile 已登录 x.com）
- Python 3.9+、selenium、geckodriver
- `G:\推特` 目录（脚本会自动创建）
- 首次执行前请确认 `G:\推特` 下该博主的 `*.推文.TXT` 状态

## 用法

```bash
python "skills\x-archiver\scripts\x_archive.py" <handle>
python "skills\x-archiver\scripts\x_archive.py" <handle> --limit 50
python "skills\x-archiver\scripts\x_archive.py" <handle> --dedup-only
python "skills\x-archiver\scripts\x_archive.py" <handle1> <handle2>
```

详细规则见 [skills/x-archiver/SKILL.md](skills/x-archiver/SKILL.md)。

## License

MIT
