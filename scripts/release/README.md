# 源码审计与打包

`python scripts/release/archive_source.py --check` 核对源码交付边界；`--output var/releases/source-audit/<新目录>` 生成并校验源码 ZIP、SHA-256 与清单。包含功能回归，排除私有配置、个人数据、依赖和历史副本。

`python scripts/release/package_backend.py --output var/releases/<新目录>` 从唯一的 `backend/src` 构建 wheel，核对根 VERSION 与包元数据。
