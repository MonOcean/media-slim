# 故障排查

先确认使用的是最新版：[GitHub Releases](https://github.com/MonOcean/media-slim/releases)。v0.2.2 的预检错误会给出**失败阶段、完整路径、异常类型、HRESULT / Win32 错误码**。

## 启动时无法创建数据目录

数据目录默认是 `%LOCALAPPDATA%\MediaSlim`。从 v0.2.2 起，如果这个目录不能创建或写入，MediaSlim 会按下列顺序尝试备用位置，并在启动后弹窗告诉你实际使用的是哪一个目录：

1. `%LOCALAPPDATA%\MediaSlim`（默认）
2. `%APPDATA%\MediaSlim`
3. `<MediaSlim.exe 所在目录>\MediaSlimData`
4. `%TEMP%\MediaSlim`

- 窗口会显示失败原因（例如 `UnauthorizedAccessException: Access to the path ... is denied`）。这是**数据目录**问题，不是源媒体目录的预检问题。
- 如果退到 `%TEMP%`，窗口会提醒该目录可能被 Windows 清理；请尽快设置一个固定的可写数据目录。
- 设置环境变量 `MEDIASLIM_DATA_DIR`（或命令行 `--data-dir`）可以指定固定数据目录，例如 `D:\MediaSlimData`。显式指定的目录不可写时**不会静默替换**，而是报告该路径和原因。
- 如果所有候选都失败，程序会显示一个错误对话框，列出尝试过的路径和错误后退出——不会再直接闪退。请检查当前用户对 `%LOCALAPPDATA%` 的权限、受控文件夹访问 / 安全软件，或直接设置 `MEDIASLIM_DATA_DIR`。
- 沙箱 / 受限环境里若 `%LOCALAPPDATA%\MediaSlim` 是之前由其他用户或管理员创建的只读目录，请让当前用户取得“修改”权限，或改用上述环境变量指向新的可写目录。
- 在“历史与设置”页的工具检查结果下方也会显示当前数据目录。

## Windows 预检“无法写入”

预检会在所选源目录创建一个 `.mediaslim.probe.<uuid>.tmp`，依次 **创建 → 写入 → 删除 → 复核**；失败不会开始转换，任务回到 DRAFT，并给出阶段、路径和权限提示。这个探针是必要的：F5 临时输出替换、`.orig` 重命名和 F8 清理都需要对源目录有创建 / 写入 / 删除权限。

如果 ACL 看起来正常、没有 Defender / 360 记录、也不是 Sandbox，先运行一次 [scripts/diagnose-windows-preflight.ps1](../scripts/diagnose-windows-preflight.ps1)（只读信息 + 创建并清理临时探针，不改媒体）：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\diagnose-windows-preflight.ps1 -Path "F:\迅雷下载\新建文件夹"
```

它会输出当前用户 / 是否提权 / 完整性级别、`icacls` 与 `Get-Acl`、卷信息、`fltmc filters` 与 `fltmc instances -v F:`、卷上的非微软驱动，并对比 .NET `FileStream` 创建临时文件、普通文件名、创建目录和 `%TEMP%` 对照。报告保存在 `%TEMP%\MediaSlim-preflight-diagnostics-*.txt`，脱敏后贴到 issue 即可定位到底是 ACL、卷、过滤驱动还是 API。

- **创建 / 写入阶段失败**：当前 Windows 用户缺少源目录的创建 / 写入权限；确认目录不是只读、不是 `C:\Windows` / `Program Files` 等受保护目录。即使能在资源管理器里读文件，也不代表能在该目录创建文件。无需管理员权限，关键是给**当前登录用户**授权。
- **删除 / 验证阶段失败**：能创建但不能删除——通常是 NTFS / SMB 缺少“删除”或“修改 (Modify)”权限，或刚创建的临时文件被 Defender、Windows Search、OneDrive / Dropbox / 同步盘 / SMB 服务端杀毒短暂占用。探针会自动重试约 1 秒；仍失败时请给当前用户“修改”权限或稍后重试。群晖等 SMB 要同时检查共享权限与文件 ACL，且建议用 UNC 路径。
- **Windows Defender 受控文件夹访问**：它可能在 Documents / Pictures / Desktop 等目录拦截未签名程序（即使资源管理器能写）。请在 Windows 安全中心 → 病毒和威胁防护 → 勒索软件防护 → 允许应用通过受控文件夹访问 中允许 `MediaSlim.Worker.exe`；企业 DLP / AppLocker / 安全软件也会造成同样现象。
- **错误里出现 `%TEMP%\mediaslim-toolcheck-…` 或“临时目录 … 不是源目录权限问题”**：这是工具能力自检所需的系统临时目录不可写，不是源目录权限。自检会依次尝试 `%TEMP%`、`MEDIASLIM_DATA_DIR`、`%LOCALAPPDATA%\MediaSlim\selftest`；可设置可写的 `MEDIASLIM_DATA_DIR` 或清理 TEMP 后重试。自检的短暂失败不再被进程内永久缓存。
- **预检通过后某个子目录文件报 `ENCODE_FAILED / 无法在源目录创建临时输出`**：根目录探针只覆盖根目录，运行时才发现某个子目录 ACL / 占用问题；该文件失败并保留原件，其他文件继续。请检查该子目录权限。
- **只读源文件**：预检会给出警告计数（F8 无法删除只读文件，会成为 `CLEANUP_FAILED` 并保留原件）；先清除只读属性，或用“仅转换，保留源文件”。
- **不要以管理员身份运行**去读映射的网络盘：提升进程看不到普通会话的映射盘；请直接用 UNC 路径。
- 第三方同步盘的“仅在线”占位文件可能被当作 reparse point 跳过。

### 创建阶段 `Access Denied`（Win32 5 / HRESULT 0x80070005）怎么查

如果错误发生在**创建阶段**，例如 `F:\迅雷下载\新建文件夹\.mediaslim.probe.<uuid>.tmp` 返回 `UnauthorizedAccessException: Access to the path ... is denied`，说明 Windows 在创建文件时拒绝了 Worker。中文路径不是原因（报错里的路径已经正确解析）。按以下顺序区分：

1. **用同一个 Windows 账号在资源管理器里测试**：进入该文件夹，右键 → 新建 → 文本文档。
   - 无法创建：目录 ACL、卷只读或安全策略在拒绝，不是 MediaSlim 误报；
   - 可以创建但 MediaSlim 失败：优先看 Windows 安全中心的保护历史，确认受控文件夹访问 / 安全软件是否拦截了 `MediaSlim.Worker.exe`。
2. **Windows Sandbox / 虚拟机**：宿主机磁盘（例如沙箱里的 `F:`）可能是只读映射。把媒体复制到沙箱本地可写目录再试（例如 `C:\Users\WDAGUtilityAccount\Desktop\Media`），或在 `.wsb` 的 `MappedFolder` 中把用于测试的文件夹设为 `<ReadOnly>false</ReadOnly>`。沙箱关闭后其中数据可能消失，不要在沙箱里处理唯一的副本。
3. **普通 Windows 的目录权限**：在 CMD 运行 `icacls "F:\迅雷下载\新建文件夹"`，确认当前用户或其所在组有 `(M)` 或 `(F)`，而不只是 `(R)`。需要授权时，在文件夹属性 → 安全 → 编辑 → 选择当前用户 → 勾选“修改” → 应用。或只针对该目录运行（可能需要所有者 / 管理员权限）：

   ```cmd
   icacls "F:\迅雷下载\新建文件夹" /grant "%USERNAME%:(OI)(CI)M"
   ```

   如果这是**从旧 Windows / 旧电脑接过来的非系统盘**，微软 Q&A 里的同类问题常见原因是 NTFS ACL 仍保存旧计算机或旧用户的 SID（即使“属性 → 安全”里看起来 Everyone 有权限）。此时先以管理员身份打开 CMD，只对这个目录取得所有权并授予当前用户完全控制（**不要把盘符 `F:` 本身当作路径**）：

   ```cmd
   takeown /F "F:\迅雷下载\新建文件夹" /R /D Y
   icacls "F:\迅雷下载\新建文件夹" /grant "%USERDOMAIN%\%USERNAME%:(OI)(CI)F" /T
   ```

   也可以完全用界面完成：文件夹属性 → 安全 → 高级 → 所有者“更改”为当前用户 → 勾选替换所有子对象权限项 → 再编辑当前用户为“修改”。权限改完后用普通权限启动 MediaSlim 重跑预检。

4. **隔离盘符 / 目录**：新建 `F:\MediaSlimTest`，再建 `C:\Users\<你的用户名>\Documents\MediaSlimTest`，各放一张图片分别预检。若 C: 可以而 F: 不行，问题在 F: 的卷或目录权限；若两者在资源管理器都能写、但 MediaSlim 都失败，重点看安全软件。
5. Windows 文件夹属性里的“只读”复选框只是资源管理器的自定义标记，通常不阻止创建文件；这里的 `Access Denied` 需要看 ACL、卷是否只读、沙箱映射或安全策略。

社区同症状资料：

- [Microsoft Q&A：升级/换机后自己的文件 Access denied](https://learn.microsoft.com/en-us/answers/questions/807031/win-11-using-account-with-admin-privileges-but-get?orderby=oldest&page=1) —— 解释旧硬盘的 NTFS 权限对应旧计算机对象 / SID，需重置所有权与权限。
- [Microsoft Q&A：Windows 11 非系统盘无法创建文件夹](https://learn.microsoft.com/zh-cn/answers/questions/4122320/win11?orderby=newest&page=1) —— 非系统盘常见 ACL 修复方式（`takeown` + `icacls` + 恢复继承）。
- [Microsoft Learn：Use and configure Windows Sandbox](https://learn.microsoft.com/en-us/windows/security/application-security/application-isolation/windows-sandbox/windows-sandbox-configure-using-wsb-file) —— `<ReadOnly>true</ReadOnly>` 会强制对映射文件夹只读；默认是 `false`。
- [Microsoft Q&A：Controlled Folder Access 会静默拦截未授权应用](https://learn.microsoft.com/en-us/answers/questions/3866239/third-party-app-cannot-read-write-files-located-in?orderby=helpful&page=1) —— 即使用户是管理员也可能被拦截，需要在 Windows 安全中心允许应用。

### 权限看起来正常、Defender / 360 无记录，但仍 Access Denied

这条失败不一定来自 ACL，也不一定写入 Defender 或 360 的拦截历史。**新电脑预装或后来安装的“电脑管家”类软件**会加载文件系统过滤驱动，按**进程映像**拦截文件创建：同一个用户、同一个令牌，用资源管理器或 CMD 能写，但 `MediaSlim.Worker.exe` 是 `UnauthorizedAccessException`；`icacls` 显示当前用户有完全控制。社区报告的实例：

- 腾讯电脑管家的 `QQSysMonX64` 驱动拦截过 `java.exe` 对文件的访问（[QQ 支持社区](https://support.qq.com/products/415334/post/177208778090547821/)）。
- 腾讯电脑管家的“文件系统保护”导致非白名单程序无法移动/重命名文件，且信任区不对此功能生效（[腾讯电脑管家反馈](https://txc.qq.com/products/381368/profile/154116/?id=164766)）。
- 联想电脑管家（火绒引擎，`wsctrl11.exe`）的文档保护按进程拦截：同一会话里 `cmd` / `node` 能写用户目录，JVM 全部 AccessDenied，`icacls` 完全允许（[社区实测记录](https://github.com/wfql1024/MultiWeChatManager/blob/c671bcfbcc47b3a3896a593078046f6c75ecd6cd/MEMORY/tmp/2026-10-24.md)）。
- Microsoft Q&A 上“目录能创建、文件 FileStream 创建即 0x80070005”的案例，卷上就同时挂着 `QQSysMonX64`、`TFsFlt` 等过滤驱动：[PowerShell FileStream creation fails with 0x80070005](https://learn.microsoft.com/en-us/answers/questions/6031361/powershell-5-1-filestream-creation-fails-with-0x80)。

检查方式（管理员 CMD）：

```cmd
fltmc filters
fltmc instances -v F:
```

看有没有 `QQSysMonX64`、`TFsFlt`、`TsFltMgr`、`wsctrl`、`sysdiag` 等非微软驱动挂在 F: 上。若有，进入对应安全软件的“文件系统保护 / 文档保护 / 勒索防护”设置，关闭该防护或把 `MediaSlim.exe`、`MediaSlim.Worker.exe` 加入信任；有些产品的“信任区”对文件系统保护不生效，需要关闭该功能（或卸载后重试）。WPS 文档保护、华为电脑管家、其他 HIPS / EDR 也可能有同样行为。判断关键：**ACL 允许、同一用户的 CMD/资源管理器能写，但只有特定程序的 FileStream 创建文件被拒**，这只能来自按进程或按映像生效的安全策略 / 过滤驱动，而不是 NTFS 权限。

获取更多信息：

- `logs\worker-*.log`（`%LOCALAPPDATA%\MediaSlim\logs`，或你的 `MEDIASLIM_DATA_DIR`）；
- Windows 安全中心 → 保护历史；
- 以 CMD 运行 `icacls "<源目录>"` 查看 ACL；`whoami /groups` 确认当前身份；
- 命令行：`MediaSlim.Worker.exe status <jobId> --json`（包含 `probeMessage` 与预检原因）。

典型的手动验证：用同一个 Windows 用户在 PowerShell 执行 `Set-Content .mediaslim.probe.test.tmp x; Remove-Item .mediaslim.probe.test.tmp`。如果资源管理器手动可写但 MediaSlim 报 Access denied，优先检查受控文件夹访问 / 安全软件 / DLP。

## SmartScreen / “Windows 已保护你的电脑”

发布产物目前没有 Authenticode 代码签名，首次运行可能弹 Microsoft Defender SmartScreen。选“更多信息 → 仍要运行”。企业环境若被策略禁用，需要管理员允许或做代码签名。签名不影响功能与安全逻辑。

## 为什么文件被跳过

常见的安全跳过（原文件保留，不算失败）：

- `LOW_GAIN`：图片节省不足 15% 或视频不足 20%；
- `TARGET_EXISTS` / `ORIG_EXISTS`：输出或 `.orig` 已存在，不覆盖、不自动加序号；
- 元数据不兼容：例如无法承诺完整保留的 IPTC、VFR、多视频流、非 `mov_text` 字幕、附件/数据流；
- 已经是高效编码的源（例如 WebP / HEIC / AVIF、SDR HEVC / AV1 / VP9）；
- 隐藏 / 系统 / `.` 开头的文件或目录、符号链接 / reparse point、应用临时文件和 `file-fp.db`。

详情见任务结果与报告（`manifest.json` / `manifest.csv`）。

## 为什么体积没有明显变小

- 低收益会被跳过，不会为了凑节省率降低已经算出的有效参数。
- 视频输出是 HEVC；部分源已高度压缩，重新编码可能收益很小。
- 质量自适应会为低质量原档提高画质下限，从而减少一点节省——这是为了画质。
- 预检里的预计大小只是估算，实际以 F4 输出为准。

## 可以撤销清理吗？

默认清理策略下 **不能**：源文件经 F8 删除后不进入回收站，也不依赖群晖 `#recycle`。第一次使用请选“仅转换，保留源文件”，或先备份。暂停 / 取消后的原件会保留；同名视频在 F5 后原文件成为 `.orig.mp4`，清理成功后被删除的是 `.orig` 备份。

## 关闭窗口 / 退出 / 崩溃后怎么办？

- 关闭窗口默认最小化到托盘，不终止任务；托盘菜单可打开窗口或彻底退出。
- 彻底退出会请求安全暂停：正在处理的文件到安全边界后停下，未完成任务在历史中保留，可之后 resume。
- 崩溃后重新打开可看历史；journal 对账只做安全状态修复，不会自动开始新的 F8。必要时重新预检 / 继续。

## 找不到任务或报告

默认数据目录是 `%LOCALAPPDATA%\MediaSlim`（任务库 `jobs.db`、`reports\<jobId>\manifest.json` / `manifest.csv`、`logs\worker-*.log`）。若设置了 `MEDIASLIM_DATA_DIR` 或用了 `--data-dir`，去该目录查看。媒体目录里只会有最终输出、临时文件、同名视频的 `.orig` 备份、`file-fp.db` 及 SQLite sidecar。

## 提交问题前

请提供：MediaSlim 版本、Windows 版本 / 架构、安装包还是便携包、源目录是本地 NTFS 还是 SMB/UNC、**完整预检阻断文字**（路径可脱敏）、是否留下 `.mediaslim.probe.*.tmp`、Windows 安全中心保护历史、以及相关 `logs\worker-*.log` 片段。不要上传真实照片、视频或未脱敏的本地路径。
