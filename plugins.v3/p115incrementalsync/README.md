# 115 网盘增量 STRM 同步

这是独立的 MoviePilot V3 插件，按 Cron 周期扫描配置的 115 网盘目录和本地目录映射。
网盘新增媒体文件时生成对应 STRM。启用清理后，网盘已不存在的 STRM 会在通过单轮删除比例检查后删除。
已有的本插件 STRM 和 `P115StrmHelper` 标准跳转链接会自动改写为本插件地址，便于切换后停用原插件。

## 配置

- 115 Cookie
- 映射目录，每行格式为 `本地目录#115网盘目录`
- 五位 Cron 周期，默认每两小时执行一次
- 媒体扩展名列表
- 是否清理失效 STRM，以及单轮最大删除比例
- MoviePilot 外部访问地址，用于写入 STRM 播放地址

STRM 使用本插件的匿名播放跳转接口。MoviePilot 地址应能由媒体播放器访问。
清理只识别本插件和原 `P115StrmHelper` 标准跳转链接生成的 STRM，手工维护的 STRM 会保留。

## 手动触发

可通过 `POST /api/v1/plugin/P115IncrementSync/sync_now` 手动执行，使用 MoviePilot Bearer API 认证。

## 限制

当前版本同步 STRM 文件本身，不下载 NFO、图片等媒体信息文件，也不触发媒体服务器刷新。
