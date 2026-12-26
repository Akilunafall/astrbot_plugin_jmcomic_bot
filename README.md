# JMComic 群聊助手

本插件基于 [hect0x7/JMComic-Crawler-Python](https://github.com/hect0x7/JMComic-Crawler-Python) 制作。搜索和下载使用上游项目提供的 `jmcomic` Python 库，插件负责 AstrBot 群聊命令、图片排版、合并转发及 PDF 补发。

## 安装

适用于 AstrBot 4.30.4 之后的版本，使用 aiocqhttp（OneBot v11）适配器。将插件 ZIP 上传至 AstrBot 插件管理页，安装 `requirements.txt` 中的依赖后启用插件。QQ 端需支持群合并转发、群历史查询及群文件发送。

## QQ 群白名单

在 AstrBot「插件 → JMComic 群聊助手 → 配置」中设置「QQ 群白名单」，每项填写一个纯数字群号（如 `123456789`），不加 `group_` 前缀，保存后生效。留空时插件不额外限制群聊；填写后，列表外的群使用 `/本子搜` 和 `/本子下` 时，插件不回复也不执行任务。清空列表即可恢复默认。AstrBot 全局白名单仍然生效。

## 群聊命令

在 QQ 群发送 `/本子搜 关键词` 搜索，发送 `/本子下 车号` 获取整本。按章节和页码排序，每张长图最多五页，整本合并为一条聊天记录，署名取机器人 QQ 昵称。若 QQ 未返回消息回执且群历史中没有匹配记录，自动补发整本 PDF，每页一图，无需确认。

安装 requirements.txt 后加载插件。原图缓存于 jmcomic_bot/downloads/albums。容器版使用项目的 data/snowluma-docker → /app/data 共享目录，发送后清理临时 JPEG。
