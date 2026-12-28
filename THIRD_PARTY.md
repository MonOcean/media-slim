# 第三方组件与许可证提示

本仓库 **不分发** 以下第三方二进制；它们由使用者安装或打包时单独提供。对外分发安装包 / 二进制前，请自行完成许可证与专利审查（本文件不是法律意见）。

| 组件 | 用途 | 上游 / 许可证（需复核） |
|---|---|---|
| SQLite（Python 内置 `sqlite3`） | 本地任务库与特征库 | SQLite 为 Public Domain |
| Flask / Werkzeug / Jinja2 | 本地 Web UI | BSD-3-Clause |
| Pillow | 图片探测与 pHash 预处理 | HPND |
| pytest | 测试 | MIT |
| PyInstaller（可选，构建时） | 独立可执行包 | GPL-2.0-or-later（含 bootloader 例外） |
| FFmpeg（ffmpeg、ffprobe） | 视频编码 / 探测 / 解码校验 / 特征抽帧 | 构建选项决定 LGPL-2.1+ 或 GPL；含 libx265 的构建通常整体按 GPL 分发 |
| x265（libx265） | H.265/HEVC 软件编码 | GPL-2.0-or-later（另有商业许可选项）；HEVC 可能涉及专利许可 |
| libwebp / cwebp | WebP 编码 | BSD-3-Clause（额外专利授予条款） |
| ExifTool | 读取 / 对比元数据 | Perl Artistic License 或 GPL（按分发方式）；Windows 便携包可能含 Perl 运行时（Artistic/GPL） |

注意：

- FFmpeg、x265、HEVC 专利、ExifTool/Perl 的许可证必须在发布安装包前逐项审查。
- 不要把上述二进制直接提交到公开仓库；用打包脚本在可信任环境中下载 / 校验并随安装包分发，同时附带对应的许可证文本与源码链接。
- WebP / ICC / XMP / MakerNotes 等元数据能力由具体 cwebp / ffmpeg 版本决定；仓库的测试依赖合成样本验证了当前路径，不代表所有真实设备容器限制已被覆盖。
