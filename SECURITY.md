# 安全与隐私

MediaSlim 会对真实媒体文件执行**不可恢复的删除**（默认清理策略下）。

## 报告漏洞

请通过 GitHub 仓库的 **Security → Report a vulnerability**（私有安全公告）报告安全问题；不要在公开 issue 中粘贴个人媒体路径、元数据或样本。维护者会先确认影响范围，再决定披露。

## 范围

值得报告的问题包括：

- 任意绕过 F4/F5/F6/清理再复核或删除了 `finalOutputPath` / 清理目标之外的文件；
- 通过 journal、崩溃恢复、符号链接 / 路径边界、并发或伪造记录造成错误删除；
- 元数据门槛被静默绕过（缺失字段被当作通过）；
- `file-fp.db` / 任务库 / 报告写入越界或非 MediaSlim 数据库被覆盖；
- 在报告中泄露预期之外的本机敏感信息（报告按设计包含本地媒体路径）。

## 隐私提示

- 代码没有遥测、云端上传、账号、密钥、自动更新或远程服务调用。
- 任务库 / 日志 / 报告位于本地系统数据目录（Windows `%LOCALAPPDATA%\MediaSlim`、macOS `~/Library/Application Support/MediaSlim`、Linux `$XDG_DATA_HOME/MediaSlim` 或 `~/.local/share/MediaSlim`；可用 `MEDIASLIM_DATA_DIR` 覆盖）；报告包含媒体路径、摘要、元数据字段名，分享前请检查。
- 测试仅使用系统临时目录与 ffmpeg 合成样本；仓库不包含真实媒体、个人路径、邮箱或凭据。
- 提交前不要放入 `.tools/`、`.work/`、`*.db`、日志或真实样本。`.gitignore` 已排除这些路径。
