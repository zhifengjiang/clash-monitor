# Clash Verge Codex Monitor

一个用于在终端持续监控本地 Clash Verge / Mihomo 的 Codex 和 Antigravity 连通性的 Python 脚本。默认免登录检查 Codex API、WebSocket 升级入口和 Antigravity API。Codex 可显式启用鉴权或 SSE/WS 生成验证。脚本通过当前路由执行探测，并在 Codex 连续网络失败后隔离测试订阅节点、尝试恢复连接。运行时需要同目录的 `codex_probe.py` 和 `antigravity_probe.py`。

节点优先级固定为：

1. 当前配置中已加载的可信节点。
2. 其他自有订阅节点。
3. 未列入可信白名单的本地订阅（仅在配置白名单时存在）。
4. 免费节点，仅作为最后兜底。

延迟阈值只影响排序，不会淘汰仍可连通的可信慢节点。

## 功能

- 自动发现 Clash Verge / Mihomo 控制接口。
- macOS 每轮读取系统实际代理设置，单独报告 HTTP/HTTPS/SOCKS 是否指向当前 Clash mixed-port。系统代理关闭、端口不匹配、PAC/自动发现或读取失败会明确提示；警告会缩短检查间隔，但不会作为节点故障触发切换。HTTP/HTTPS 正常时允许 SOCKS 关闭。Clash 启用 TUN 时提示依赖 TUN，仍不声称验证了实际流量接管。
- 系统代理异常时输出诊断明细，正常时不重复列出各协议设置。系统代理状态反映设置情况，应用的实际流量需要单独验证。
- 默认 `network` 模式：通过代理建立 TLS，匿名访问 Codex 模型接口和 WebSocket 升级入口。识别预期的 HTTP 401 JSON 认证响应，证明入口可达；不读取本地 Codex 凭据或 provider 配置，不触发模型推理，不使用生成 token。
- 每轮通过当前 mixed-port 免登录检查 Antigravity 模型目录接口，并通过 Google 自身 GeoIP（`www.youtube.com/premium` 的 `INNERTUBE_CONTEXT_GL`）与 Cloudflare Trace（`/cdn-cgi/trace` 的 `loc`）交叉核对出口地区及 Clash 实时节点一致性。
- 默认开启 Antigravity 地区资格与自动切换闭环：当 Google 判定出口地区属于不支持名单（默认 `CN,HK,MO,RU,BY,CU,IR,KP,SY`）、API 不可达、或本机 Antigravity 客户端日志在当前节点生效后出现新的 `403 LOCATION_NOT_ELIGIBLE` / `400 FAILED_PRECONDITION` 时，达到失败阈值后会自动切换并只接受同时满足 Codex 与 Antigravity 地区的候选节点；可用 `--no-antigravity-switch` 关闭 Antigravity 触发切换。
- 可选显式鉴权网络测试：通过 `--codex-auth-mode chatgpt` 或 `api-key` 验证真实鉴权、模型列表 HTTP 200、WebSocket 101 握手及随机 ping/pong 往返。
- ChatGPT 登录模式额外访问真实网页首页；即使 `/cdn-cgi/trace` 返回 200，也会显示首页是否被 Cloudflare challenge 拦截。该网页层挑战不参与节点淘汰，最终仍以真实鉴权 API 和 WebSocket 探测决定是否切换，避免所有节点被反复轮换。
- 可选 `generation` 模式：SSE、WebSocket 都要收到正确文本及 `response.completed` 才通过。生成模型必须显式选择，不自动继承桌面端模型。
- 匿名测试中的预期 401 只证明后端入口可达，不代表登录、WebSocket 会话或生成成功。HTML 挑战页、无法识别的 401、403、重定向及服务端故障均不会误报通过；显式鉴权/生成测试中的 401 仍报告受阻。
- 默认测试固定使用 Codex 官方后端，与本地登录、API Key 和自定义 provider 无关。显式选择 API Key 鉴权时使用 OpenAI API 后端。
- 鉴权、模型/参数配置、额度/限流和服务端错误单独报告“受阻”，不会因此遍历切换节点。
- 测试当前配置或全部订阅中的节点延迟。
- 连续多轮失败后才切换，避免瞬时网络抖动。
- 只切换 ChatGPT 当前路由上的 `select` 策略组。
- 正在使用免费备用或白名单外节点时，先尝试当前配置里已加载的可信节点，再检查其他可信订阅；两者都不可用才继续保留备用节点。
- 跨订阅切换以本地基础配置为模板，只注入已验证的单个节点；订阅中的规则、DNS、TUN、端口、控制接口和策略组不会覆盖本地配置。
- 提交前会再次核对 API 可见的规则、端口、节点名称及全部策略组结构，并确认包含 DNS/TUN/节点定义的本地回滚参考文件没有变化；任一检查不一致都会拒绝重载。
- 切换失败会恢复提交前的配置及各 Selector 原选择；候选测试或回滚期间检测到手动切换时会停止且不覆盖，回滚失败会立即停止本轮后续切换。
- 支持免费备用订阅缓存和可用性统计。
- 支持持续监控、单次检查、清屏刷新和日志输出。

## 环境要求

- Python 3.9 或更高版本。
- 本机正在运行 Clash Verge Rev、Mihomo、Clash Meta 或兼容核心。
- 可访问 Clash 外部控制接口，或提供 Unix socket。
- 可选：安装 `PyYAML`。如果未安装，脚本会使用系统 Ruby 的安全 YAML 解析模式；不会反序列化 YAML 对象。

## 首次升级注意

旧版本曾把整份免费订阅配置加载到主 Clash。若当前 Clash 仍显示 `免费源...` 策略组，先在 Clash Verge 中手动重新加载你平时使用的正常配置，再启动新版监控器。修改脚本本身不会触碰当前运行中的 Clash。

## 快速开始

直接运行，无需 Codex 登录、API Key 或探测模型：

```bash
./monitor_clash_verge.py
```

只检查一次：

```bash
./monitor_clash_verge.py --once
```

只检查当前已加载配置：

```bash
./monitor_clash_verge.py --current-only --once
```

只验证当前路由、不执行自动切换：

```bash
./monitor_clash_verge.py --current-only --no-auto-switch --once
```

需要额外验证鉴权和 WebSocket ping/pong 时，可显式使用已有 Codex 登录：

```bash
./monitor_clash_verge.py --codex-auth-mode chatgpt --current-only --no-auto-switch --once
```

也可在环境中设置 `OPENAI_API_KEY`，通过 API Key 执行这项额外验证，无需本地 Codex 登录：

```bash
./monitor_clash_verge.py --codex-auth-mode api-key --current-only --no-auto-switch --once
```

启动后立即执行首轮网络/协议检查，后续间隔默认按 30、60、90、…、300 秒逐轮增加，到 5 分钟后保持。Codex 或 Antigravity 探测失败或受阻、重试后才成功、发生异常时，间隔重置为 30 秒。后续无错误轮次再每次增加 30 秒，连续出错则保持 30 秒。即使本轮通过切换恢复了连接，也会先回到短间隔观察。

`--interval` 设置间隔上限（默认 300 秒），`--retry-interval` 设置启动及出错后的间隔（默认 30 秒），`--interval-step` 设置每轮增量（默认 30 秒）。起始间隔不会超过上限。间隔按两轮开始时间计算，检查耗时会扣除；单轮耗时超过目标间隔时，结束后立即开始下一轮，不会并发补跑。每次重启都从短间隔重新开始。

重试、候选验证和切换复查沿用所选模式，网络模式下也不会自动触发生成。

需要验证实际模型输出或 SSE 时，提供有效凭据并显式选择生成模式和账号支持的探测模型，例如：

```bash
./monitor_clash_verge.py --probe-mode generation --openai-stream-model gpt-5.6-luna --current-only --no-auto-switch --once
```

生成模式每轮执行一次 SSE 和一次 WebSocket 生成，会使用所选模型对应的账号额度；重试、候选验证和切换复查会增加调用。可加 `--codex-auth-mode api-key` 使用 API Key，免去本机 Codex 登录。便宜模型可以验证共同的网络与生成传输链路，但不能证明另一模型的权限、额度或服务状态。默认网络模式不会执行这些生成请求。

指定控制接口和密钥：

```bash
CLASH_API=http://127.0.0.1:9097 CLASH_SECRET=your-secret ./monitor_clash_verge.py
```

通过 Unix socket 连接：

```bash
./monitor_clash_verge.py --unix-socket /tmp/verge/verge-mihomo.sock
```

Clash Verge 服务模式可能使用 `/var/run/clash-verge-service/users/<UID>/verge-mihomo.sock`，而配置文件仍保留临时目录中的旧路径。脚本会按当前用户 UID 自动发现该服务 socket，无需手动指定路径或启用 HTTP 控制端口；同时兼容上面的旧 socket 路径。

禁用自动切换：

```bash
./monitor_clash_verge.py --no-auto-switch
```

指定要切换的策略组：

```bash
./monitor_clash_verge.py --switch-group 大哥云
```

先验证流程但不修改主 Clash：

```bash
./monitor_clash_verge.py --dry-run-switch --once
```

## 常用参数

- `--codex-auth-mode`：`auto`（默认）在网络模式中免登录，在生成模式中优先使用 Codex 登录文件、缺少登录时读取 API Key；`none` 明确选择免登录网络测试；`chatgpt` / `api-key` 显式启用对应鉴权验证。
- `--codex-auth-file`：指定显式鉴权/生成验证使用的 Codex `auth.json`；只读，不自动刷新、修改或复制。默认免登录测试不读取此文件。
- `--probe-mode`：Codex 验证模式。`network`（默认免登录，无模型生成）或 `generation`（需要有效凭据，验证 SSE 和 WebSocket 完整生成）。
- 使用 `--no-antigravity-probe` 关闭 Antigravity API、Google/Cloudflare 地区检测和客户端日志熔断。
- 使用 `--no-antigravity-switch` 保留 Antigravity 探测日志，但不因 Antigravity 地区不支持或连接失败触发自动切换。
- 使用 `--antigravity-blocked-regions` 自定义 Antigravity 不支持的国家/地区代码（逗号分隔，默认 `CN,HK,MO,RU,BY,CU,IR,KP,SY`）。
- 使用 `--antigravity-client-log [PATH]` 始终输出客户端日志中最近一次 Google 地区拒绝记录（含历史）；默认也会静默监测 `~/Library/Logs/Antigravity/language_server.log` 在当前节点切换之后新出现的拒绝以触发实时熔断。
- `--openai-stream-model`：生成模式必须显式指定模型，也可通过 `OPENAI_STREAM_TEST_MODEL` 设置；网络模式不使用模型。
- `--stream-timeout`：每项 Codex API/SSE/WS 探测的总时限，默认 45 秒。
- `--interval`：监控间隔上限，默认 300 秒（5 分钟）。
- `--retry-interval`：启动及出错后重置的间隔，默认 30 秒，不超过间隔上限。
- `--interval-step`：每轮无错误后增加的间隔，默认 30 秒。
- `--timeout`：节点延迟测试及 Antigravity 探测超时时间，默认 5000 毫秒。
- `--route-retries`：每轮综合路由探测次数，默认 3。
- `--failure-threshold`：连续失败多少轮后才允许切换，默认 2。
- `--slow`：超过该延迟标记为偏慢，默认 1200 毫秒。
- `--deep-probe-fast-ms`：候选优先延迟，不是硬淘汰线。
- `--deep-probe-max-candidates`：限制免费候选的综合探测数量；不限制可信候选。
- `--base-config`：用于安全注入节点的本地基础配置，默认是 Clash Verge 的 `clash-verge.yaml`。
- `--trusted-profile-uid`：可重复指定可信订阅 UID；设置后，`profiles.yaml` 中未列入的订阅只按未知备用处理。
- `--show-nodes`：显示节点明细。
- `--show-errors`：显示失败错误明细。
- `--clear`：每次刷新前清屏。
- `--log-file`：自定义日志文件名或绝对路径；相对路径统一放在脚本所在目录的 `logs/` 下。
- `--no-log-file`：不写入日志文件。
- `--no-free-backup`：禁用所有免费备用节点和免费订阅。

## 运行产物

脚本运行时可能生成以下文件或目录，这些内容包含本机状态、订阅缓存或监控日志，不应提交到公开仓库：

- `logs/`：监控日志、轮转备份和历史归档。
- `clash-free-stats.json`
- `.clash-monitor-cache/`
- `__pycache__/`

日志默认写入脚本所在目录的 `logs/clash-monitor.log`，与启动命令的工作目录无关。终端输出同步写入文件并去掉颜色转义，每次启动追加会话记录。单文件达到约 5 MiB 时轮转，最多保留 5 份备份（`.1` 最新，`.5` 最旧）；轮转只管理当前日志及其备份。文件权限为 `0600`。`--no-log-file` 可关闭文件日志。

正常检查通过且系统代理无异常时，每轮仅输出一行时间和验证结果，终端与文件保持一致，不再重复打印系统代理设置、路由、标题、协议详情、空行或等待倒计时。正常的路由变化和后续无错误的恢复轮次也使用简短输出。例如：

```text
2026-09-21 12:30:00 | Codex 免登录连通性验证：通过 | Antigravity API：可达（匿名 HTTP 401，入口正常） | 出口地区：Google SG / Cloudflare SG（与 Antigravity 同节点 新加坡 02）
```

验证失败或受阻、系统代理异常、重试后成功以及本轮故障恢复时保留详细日志；持续异常的每轮也保留诊断原因。候选节点测试、切换及 `--always-test-nodes` 指定的节点检查仍保留操作记录。启动和停止时仍记录会话信息。

例如，`--log-file validation.log` 会写入 `logs/validation.log`，同样按大小轮转；绝对路径则按指定位置写入。旧的根目录日志集中保存在 `logs/archive/`，不参与自动清理。不要再使用根目录的日期日志名或个人名称日志。

后台运行时可仅保留内置日志，避免生成 `nohup.out` 或重复的终端日志：

```bash
nohup ./monitor_clash_verge.py > /dev/null 2>&1 &
```

并行启动多个监控进程时，请用不同的 `--log-file` 文件名，避免争用同一份轮转日志。

修改脚本后需要重启已经运行的监控进程。历史日志中的旧“预检/未验证”记录会保留，新版本不再生成这类成功记录。

成功跨订阅切换时，还会在 Clash Verge 数据目录交替生成两个私有运行时配置：

- `clash-monitor-runtime-a.yaml`
- `clash-monitor-runtime-b.yaml`

两个槽位用于事务回滚，权限会设置为仅当前用户可读写。它们始终由本地基础配置派生，不会采用免费订阅的顶层配置。

这些文件已在 `.gitignore` 中排除。

## 说明

Antigravity 探测向 `https://daily-cloudcode-pa.googleapis.com/v1internal:fetchAvailableModels` 发送匿名目录查询，并结合 Google 自身 GeoIP（`https://www.youtube.com/premium` 的 `INNERTUBE_CONTEXT_GL`）与 Cloudflare Trace（`https://www.cloudflare.com/cdn-cgi/trace` 的 `loc`）交叉判断出口地区。脚本读取 Clash `/connections` 核对三者是否走同一节点，并检查 `aicode.googleapis.com` 与 `generativelanguage.googleapis.com` 的分流一致性；若 Google 与 Cloudflare 地区不一致，会在日志中提示“疑似 Google IP 送中或双栈分流差异”。

地区资格默认以与 Antigravity 同节点的 Google GeoIP 为准（Google 节点分流不同时不会误判切换）；命中不支持地区（默认 `CN,HK,MO,RU,BY,CU,IR,KP,SY`）或 API 不可达时，会自动计入失败次数并在候选节点与切后复查阶段淘汰不合规节点。如需恢复仅按 Codex 切换，可传 `--no-antigravity-switch`。

客户端日志熔断会对比日志时间与当前节点生效/切换时间戳：早于当前节点生效时间的拒绝仅作为“历史”展示（传 `--antigravity-client-log` 时输出）；晚于当前节点生效时间的新 `403 LOCATION_NOT_ELIGIBLE` 或 `400 FAILED_PRECONDITION` 会立即触发当前节点熔断并推动自动切换，切换成功后自动更新时间戳水印，避免旧日志误杀新节点。

脚本默认会排除香港节点，并跳过名称中类似“剩余流量”“套餐到期”的订阅信息节点。可以通过 `--exclude-regex` 和 `--skip-candidate-regex` 调整匹配规则。

默认把 Clash Verge `profiles.yaml` 中由你添加的远程订阅视为自有/可信，把内置免费源和 `--free-url` 视为免费备用。若 `profiles.yaml` 里也混有公共订阅，请使用 `--trusted-profile-uid` 明确可信 UID；所有可信候选失败后，才会考虑未列入白名单的订阅和免费源。

没有 `mixed-port` 时，监控器无法验证切换后的实际 ChatGPT 路由，因此不会执行自动切换。控制接口只接受本机回环地址或本地 Unix socket。

所有业务探测都通过显式 `127.0.0.1:mixed-port` CONNECT 隧道建立 TLS，不受 `NO_PROXY` 绕过影响，也不跟随 HTTP 重定向。默认匿名请求不携带 `Authorization` 或账号标识。显式鉴权时，ChatGPT 登录凭据仅发送到 `chatgpt.com:443/backend-api/codex/`；API Key 仅发送到 `api.openai.com:443/v1/`。支持 Codex 的 `CODEX_CA_CERTIFICATE` / `SSL_CERT_FILE` CA 配置，仍然校验 TLS 证书。

默认免登录测试使用 Codex 的 `/models` 和 `/responses` WebSocket 升级入口：前者检查有效模型列表或预期认证响应，后者发送真实 Upgrade 请求并检查预期认证响应。只有 TLS 校验通过、HTTP 401 且 JSON 明确表示需要认证才接受该 401；普通网页、挑战页或其他错误不通过。该范围覆盖代理到 Codex 后端入口的连通性，不代表 WebSocket 已升级、ping/pong、SSE、登录状态、模型权限或生成已通过。

显式 ChatGPT 鉴权使用相同 Codex 后端，API Key 鉴权使用 `/v1/models` 和 WSS `/v1/responses`。鉴权网络测试执行模型列表读取、WebSocket 握手和控制帧往返，不发送 `response.create` 或模型输入。

生成模式额外调用 HTTPS `/responses`（API Key 为 `/v1/responses`），并通过 WebSocket 发送 `response.create`。每次生成使用随机校验口令、空工具列表及 `store: false`，只发送探测文本，不读取工程内容或创建桌面任务。WebSocket 不会自动回退到 SSE。

显式鉴权网络测试和生成测试都验证 `Sec-WebSocket-Accept`。鉴权网络测试要求 pong 内容与发送的随机 ping 完全一致，只有握手、错误 pong、提前断开或超时均不能通过。生成模式还要求 SSE/WS 正确文本增量与正常完成事件，处理数据分片和 ping/pong；错误事件、无有效输出或未完成就断流均失败。Codex 网关可能省略 SSE Content-Type 或完成事件中已发送过的 output，此时仍须通过事件格式、文本校验及完成状态检查。

日志示例：

```text
2026-09-21 12:30:00 | Codex 免登录连通性验证：通过 | Antigravity API：可达（匿名 HTTP 401，Google 地区资格未验证） | 出口地区（Cloudflare）：SG（与 Antigravity 同节点 新加坡 02）
2026-09-21 12:30:00 | Codex 网络/协议验证：通过
2026-09-21 12:30:00 | Codex 生成验证：通过
Codex 网络/协议验证：受阻 - API：鉴权失败，HTTP 401（请求失败）；本轮停止节点切换
```

`--strict-stream-probes` 保留为 `--probe-mode generation` 的兼容参数，需同时指定探测模型。`--quick-route-only` 和三个 `--skip-*-probe` 参数已停用，应通过 `--probe-mode` 明确选择验证范围。默认网络测试不读取登录文件、环境 API Key 或本地 provider 配置，登录缺失、损坏或过期都不会阻止测试。仅显式鉴权/生成测试要求有效凭据；生成模式还必须指定模型，且不支持 `--codex-auth-mode none`。仅存于系统钥匙串的凭据无法用于显式 ChatGPT 鉴权测试，可改用 API Key 模式。

`--once` 退出码：0 表示所选 Codex 验证通过，1 表示 Codex 网络/协议验证失败，2 表示控制接口错误，3 表示订阅/配置检查错误，4 表示日志文件错误，5 表示鉴权、额度、配置或其他原因导致 Codex 验证受阻。

测试：`python3 -m unittest discover -s tests -v`。单元测试使用模拟的网络响应；实际联机验证使用上面的 `--current-only --no-auto-switch --once` 命令。后端探测验证指定代理的真实业务链路，不覆盖桌面 UI、其他插件和长时间空闲后的重连行为。
