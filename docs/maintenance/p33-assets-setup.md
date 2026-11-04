> 2026-11-03 第二项归位：当前唯一前端 `frontend`、采集器 `services/portal-collector`、解析器 `services/document-parser`、工程入口 `scripts/project.ps1`。正式源码不再加载旧 Personal 业务目录；私有安装/数据仍原地，生产未切换。新入口必须使用明确配置，不使用以下历史默认命令操作生产。详见 [第二项交付](前端与独立服务迁移交付.md)。

# 个人附件解析环境安装

当前支持的环境是 Windows、项目路径 `D:\SoftwareProjects\BJUT-agent`、Python 3.11 和默认 Ubuntu WSL。DOC 的路径与断网检查按该部署编写；迁移其他目录或平台需适配并重新验证，不能直接声称可移植。

## Python 解析器

先按项目安装说明建立 `backend/.venv`，再从代码根目录执行：

```powershell
.\work\P3_Intranet\Personal\tools\SetupAssets.ps1
.\work\P3_Intranet\Personal\tools\SetupAssets.ps1 -CheckOnly
```

首次命令通过 pip 安装锁定依赖，需要可用的包源；检查命令只检查既有环境，不下载安装或改后端环境。解析时运行独立的 `AssetRuntime/.venv/Scripts/python.exe`，OCR模型随固定安装包提供，工作进程禁止网络。锁文件包含当前验证环境及生成合成测试文件所用的依赖。

## DOC 本机转换器

其余文件格式不依赖 LibreOffice。旧版DOC需要以下额外准备；脚本不会自动安装WSL、获得root权限或下载转换器。

1. 准备默认Ubuntu WSL，确认以下本机断网命名空间命令成功：

   ```powershell
   wsl.exe -u root -e unshare -n -- true
   ```

2. 将可信来源的 `LibreOffice_26.2.6_Linux_x86-64_deb.tar.gz` 放在 `AssetRuntime/downloads`。本次验证的SHA-256为 `fd0e8f8f2408dd2e5b90286e60f3f97cf566ba441cd48cfc5bcc68067303e0bc`；先核验，校验不符不得继续。此校验仅适用于该固定归档，不适用于其他版本。

   ```powershell
   Get-FileHash .\work\P3_Intranet\Personal\AssetRuntime\downloads\LibreOffice_26.2.6_Linux_x86-64_deb.tar.gz -Algorithm SHA256
   ```

3. 在WSL中解包到项目目录，不使用系统安装或更改默认Office：

   ```bash
   cd /mnt/d/SoftwareProjects/BJUT-agent/work/P3_Intranet/Personal/AssetRuntime
   mkdir -p libreoffice-debs office-root
   tar -xf downloads/LibreOffice_26.2.6_Linux_x86-64_deb.tar.gz -C libreoffice-debs
   find libreoffice-debs -name '*.deb' -exec dpkg-deb -x '{}' office-root \;
   ```

4. 通过 `ldd office-root/opt/libreoffice26.2/program/soffice.bin` 检查运行库。当前部署还需来自匹配Ubuntu发行版的 `libnss3`、`libnspr4`；取得对应deb后用 `dpkg-deb -x <包> office-root` 解包到项目目录。不同Ubuntu版本还可能缺少其他库；缺失时保留错误，不放宽断网要求。

5. 将 `AssetRuntime/office-runtime.example.json` 复制为同目录的 `office-runtime.json`，确认实际解包路径、库目录和 `network_isolation=unshare-root-net`。实际配置、转换器、下载包及虚拟环境均被Git排除。

6. 在 `unshare -n` 中以配置里的 `LD_LIBRARY_PATH` 运行 `soffice --version`，再通过资料管理上传一份**合成DOC**验证转换、段落／表格定位和下载。转换关闭宏、使用独立用户配置，超时或无法隔离网络时拒绝解析。DOC定位为转换后的段落或表格，不是原生物理页。

这份说明及依赖导入检查不等于在全新机器上完成部署验收。原件、正文、页码／单元格／图片区域和无网络转换仍需在目标环境检查。

## 数据结构

普通服务启动不自动迁移既有个人库。先备份，在全新恢复副本验证后，显式执行 `upgrade_processing.py` 和 `upgrade_assets.py`；完整命令见 [附件维护](p33-assets.md)及[异常恢复维护](p33-processing.md)。禁止为安装解析器重置正式库、修改 `.env` 或改用其他端口。
