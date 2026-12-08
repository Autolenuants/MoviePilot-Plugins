# 115云下载

把 115 云下载（离线下载）接入 MoviePilot，作为可直接订阅、可跟踪进度、可自动整理入库的下载器。

- 插件 ID：`Cloud115Offline`
- 配置前缀：`cloud115offline_`
- 最低 MoviePilot 版本：v2.13.14（在 v2.15.6 上验证）

## 为什么是一个网关

MoviePilot 的下载器类型是封闭实现，`DownloaderType` 只有 qbittorrent / transmission / rtorrent，
模块由宿主扫描 `app/modules` 加载，第三方插件无法注册新的下载器类型。

因此本插件在 MoviePilot 进程内启动一个实现了 qBittorrent WebAPI v2 子集的本地 HTTP 网关，
MoviePilot 侧按「qBittorrent 类型 + 本机地址」接入，网关把每一次调用翻译成 115 云下载操作：

```
MoviePilot 下载链 / 整理链
        │  qBittorrent WebAPI v2（add / info / files / filePrio / pause / delete / tags）
        ▼
插件内置网关  ── 本地任务表（持久化，含 info_hash 与 115 任务映射）
        │  p115client（Cookie 模式，签名与加密由库负责）
        ▼
115 云下载  →  落地到 115 指定目录  →  本机挂载（CloudDrive2 / alist / rclone）
        ▼
MoviePilot 整理链按挂载路径扫描 → 刮削入库
```

这样做不需要改动 MoviePilot 源码，升级宿主不会失效，订阅与整理链也能正常识别任务。

## 前置条件

1. 115 目录必须在本机可读：115 云下载完成后文件在云端，MoviePilot 只能通过挂载整理入库
2. 115 Cookie：推荐复用 [115网盘STRM助手](p115strmhelper) 已登录的 Cookie，也可手动填写
3. `p115client`：已写入插件目录的 `requirements.txt`，安装插件时会自动安装

## 配置项

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| 启用插件 | 关 | 开启后网关才会启动 |
| 保存后立即自检 | 关 | 保存时执行一次 Cookie 与配额检查 |
| 删除任务时同时删除 115 文件 | 关 | 关闭时删除任务只移除 115 云下载任务，保留云端文件 |
| Cookie 来源 | 复用 P115StrmHelper | 可选「手动填写」 |
| 115 Cookie | 空 | 仅在手动模式或复用失败时使用 |
| 云下载保存目录 ID | `0` | 115 中接收云下载文件的目录 ID，`0` 为根目录 |
| 网关端口 | `11580` | MoviePilot 连接网关使用，需与下载器配置一致 |
| 状态同步间隔（秒） | `30` | 建议不低于 15 秒，过快可能触发 115 风控 |
| 默认保存路径 | 空 | 115 目标目录在本机的挂载路径，作为任务默认保存目录 |

## 在 MoviePilot 中接入

「设置 → 下载器 → 新增」：

| 字段 | 填写 |
| --- | --- |
| 类型 | qBittorrent |
| 地址 | `127.0.0.1` |
| 端口 | 插件中配置的网关端口，默认 `11580` |
| 用户名 / 密码 | 任意填写（网关不校验，但 MoviePilot 要求非空） |
| 下载目录 | 115 目标目录在本机的挂载路径，例如 `/115/云下载` |

下载目录必须与「云下载保存目录 ID」指向的 115 目录是同一个目录的两种视图，
否则 115 把文件放到 A 目录、MoviePilot 去 B 路径找文件，整理一定失败。

## 下载流程

1. 订阅命中后 MoviePilot 调用 `torrents/add`，网关登记本地任务
2. 需要选集时 MoviePilot 会「暂停添加」，此时网关先不提交 115
3. MoviePilot 读取 `torrents/files`、调用 `torrents/filePrio` 取消不要的集
4. MoviePilot 调用 `torrents/resume`，网关此时才提交：有完整文件清单且存在取消勾选时走
   `add_task_bt` 并带上 `wanted`（真选集），否则走 `add_task_urls`（磁力整包）
5. 定时任务按同步间隔拉取 115 任务列表，写回进度与状态
6. 115 完成后网关把任务置为 `stalledUP`，MoviePilot 判定完成并整理入库
7. 整理完成后 MoviePilot 打「已整理」标签，必要时删除任务（默认保留云端文件）

## 已知限制

1. 115 云下载没有做种，任务完成后状态为 `stalledUP`，不产生上传量
2. 进度来自 115 的 `percentDone`，是离散采样，`dlspeed` 由两次采样差值估算，仅供展示
3. 选集只对 BT 任务有效：115 拒绝该 info_hash 时网关退化为磁力整包提交并记录日志
4. 磁力链没有文件清单，只能整包下载，选集记录仅作展示
5. 暂停是 115 侧的真实暂停，普通 HTTP 与电驴任务在部分账号上可能不支持暂停
6. 任务匹配依赖 info_hash，115 未返回时用磁力链 `btih` 或名称匹配

## 排错

| 现象 | 排查方向 |
| --- | --- |
| 下载器测试连接失败 | 插件是否启用、网关端口是否被占用，查看插件页提示与 MoviePilot 日志 |
| 添加任务失败 | Cookie 是否过期、云下载配额是否用尽、115 是否拒绝该种子，日志会带 115 原始错误 |
| 任务一直排队 | 115 侧任务未创建成功，或 info_hash 与列表匹配不上 |
| 完成后不整理 | 挂载路径是否正确、`content_path` 是否存在、下载目录是否指向同一目录 |
| 缺少依赖 p115client | 在插件目录安装 `requirements.txt` 后重启 MoviePilot |

日志前缀为 `115云下载`，网关访问日志为 `[115网关]`（debug 级别）
