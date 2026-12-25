# Hermes Status Rail（状态栏）

给 [Hermes Agent](https://hermes-agent.nousresearch.com) 加一条**右侧常驻状态栏**：一个形象、一个实时状态
（思考 / 干活 / 创作 / 里程碑 / 完成）、一张由 agent 的 `todo_list` 驱动的**本轮任务卡**、一小段最近动作，
以及一张显示上下文占用、本会话累计 tokens 和压缩次数的**上下文卡片**。
同一个插件包同时服务 **桌面 App** 和**浏览器 Webapp（:9120）**。

**[在 Hermes Desktop 里安装](hermes://plugin/install?repo=lee1985-cn/hermes-status-rail&enable=1)**

GitHub 会洗掉 `hermes://` 链接，复制下面这行粘到浏览器地址栏也行：

```
hermes://plugin/install?repo=lee1985-cn/hermes-status-rail&enable=1
```

![状态栏在 思考 / 干活 / 创作 / 完成 之间循环](docs/states.webp)

上图是出厂默认（动图，四个状态循环）：代码画的内置头像、英文文案、不带任何素材文件。
静态帧见 [docs/screenshot.webp](docs/screenshot.webp)，2:1 宣传横幅见 [docs/banner.webp](docs/banner.webp)。

**你能得到什么**：一个会跟着 agent 状态变的形象、一张由 `todo_list` 驱动的本轮任务卡、最近几条动作记录，
以及一张上下文卡片（上下文窗口占用 + 本会话累计 tokens + 压缩次数）——
在桌面 App 和浏览器 Webapp 的右侧栏里。可见的东西都是设置项；默认零素材（形象用代码画），包里不含任何个人东西。

## 安装

```bash
# 已上架官方插件目录，按名字装
hermes plugins install hermes-status-rail --enable

# 或从源码/自己的 fork 装（等价于上面的链接）
hermes plugins install lee1985-cn/hermes-status-rail --enable
```

需要 **Hermes 0.23.0 或更新版本**（`plugin.yaml` 里的 `requires_hermes`）。

装完还要打开两个开关：

1. **技能与工具 → 插件**（Capabilities → Plugins）里打开 **Status Rail**；
2. `⌘K` → **Reload desktop plugins**（或刷新浏览器页面）。

装好之后右侧会出现「Hermes / 助手」栏。新版壳下它是右侧统一面板里的一个标签（每次页面加载都会归位到右侧面板；
经典壳下可以自由拖动并保留位置）。除此之外没有别的配置要做——
除非你想改名字、语言或换成自己的形象。

## 设置

设置在 `plugin.yaml` 的 `config_schema` 里声明，存在 `config.yaml` 的 `plugins.entries.hermes-status-rail.settings`：

| 键 | 默认值 | 含义 |
|---|---|---|
| `display_name` | `Hermes` | 栏目标题、状态栏小件和标签页上显示的名字 |
| `tagline` | `Hermes` | 名字后面的小字；留空则隐藏 |
| `language` | `auto` | `auto` / `zh` / `en`，控制栏内文案和任务标签语言；`auto` 跟随 App 语言 |
| `avatar` | `builtin` | `builtin` 用代码画头像；`media` 播放你自己的视频/海报 |
| `media_dir` | 空 | 放各状态视频/海报的目录（绝对路径，或相对插件目录）；留空 = 插件自带的 `assets/` |
| `media_map` | `{}` | 单状态覆盖，例如 `{"thinking": {"video": "videos/thinking.mp4", "poster": "posters/thinking.jpg"}}` |
| `state_file` | 空 | 快照文件路径；留空 = `<hermes home>/plugin-data/hermes-status-rail/state.json` |
| `show_context` | `true` | 上下文卡片（进度条 + 累计 tokens + 压缩次数）；关掉整块隐藏 |
| `show_session_stats` | `true` | 上下文卡片里的会话行（轮数 / 步数 / 时长）；还需要 profile 的会话库，探测不到自动隐藏。压缩次数不受这个开关影响：只要上下文卡片还开着，侧栏仍会每 5 秒轮询 `/session-stats`（读 `state.db`、扫日志、按需更新计数缓存）；要停掉轮询请关 `show_context` |
| `show_todos` | `true` | 侧栏待办摘要与整页（仅当 profile 有 `scripts/todo_ledger.py`）；关掉即使有脚本也不注册入口 |
| `show_preview` | `true` | 预览状态那一行（待机 / 思考 / 干活 …），只预览卡片头像，不写状态文件 |
| `show_plan` | `true` | 本轮任务卡片（任务列表 + 进度条） |
| `show_history` | `true` | 最近动作列表（带时间戳的工具步骤） |

```bash
hermes config set plugins.entries.hermes-status-rail.settings.display_name "Ada"
hermes config set plugins.entries.hermes-status-rail.settings.language zh
hermes plugins config hermes-status-rail          # 交互式改同一批键
```

### 用自己的形象素材

把 `avatar` 设成 `media`，`media_dir` 指向一个按状态分好文件的目录：

```
videos/idle.mp4      posters/idle.jpg
videos/thinking.mp4  posters/thinking.jpg
videos/working.mp4   posters/working.jpg
videos/creating.mp4  posters/creating.jpg
videos/milestone.mp4 posters/milestone.jpg
```

`media_map` 可以覆盖其中任意路径（相对 `media_dir`）。文件缺失时按 **视频 → 海报 → 内置头像** 三级回落，
栏位永远不会因为缺文件而崩。`done` 和 `error` 是可选槽：放了 `videos/done.mp4` / `videos/error.mp4`
（或用 `media_map` 覆盖）就用它自己的片子，没放就沿用 `idle`。

### 形象套 —— 多套形象，在栏里直接管

一套**形象套**＝一个角色或一身衣服的五个状态视频。形象套全在插件里管：点栏头右上角的**形象**，
上传、改名、切换、删除都在里面，不用改配置文件、不写绝对路径、不用手放文件。

- 存放：`<hermes 目录>/plugin-data/hermes-status-rail/media/sets/<id>/` + `index.json`
- 每个状态：一个视频（`mp4`/`webm`，≤ 80 MB）＋可选封面（`jpg`/`png`/`webp`，≤ 8 MB）
- 可选状态：面板里「可选状态」一栏可以传 `done` / `error` 的专属视频；留空就沿用 `idle`，
  也不影响 5/5 完整度标记
- 上传一套形象后 `avatar` 自动变成 `media`，不用再翻第二个开关
- **自动轮换**是整套整套地换，不是单个视频：每 N 分钟（默认 360）换到下一套。用时钟算当前是哪一套，
  所以每台设备同一时刻看到的是同一套，刷新页面也不会跳
- **不参加轮换**：每套右边有个轮换胶囊，点「参与轮换」变成「不轮换」就把它踢出循环，再点一下放回来。
  面板上显示轮换池大小（`轮换池 2/3`）。被排除的那套时钟永远不会选中，但手动切过去仍然可以；
  全部排除＝轮换没东西可换，退回最后一次手动选中的那套
- 没有形象套时，`media_dir` / `media_map` 照旧作为兜底，老配置不受影响
- **没有素材也行**：内置头像是代码画的，每个状态有自己的动效——空闲呼吸光环、思考脉冲点、
  干活旋转弧、创作流动弧、里程碑闪星、完成收尾对勾、出错抖动。系统开了「减少动态效果」就静止不动
- **示例形象包**：想先试试形象套又不想自己画，打开**形象**抽屉点「一键拉取示例形象包」：后端下载固定
  Release 上的那个 zip（[hermes-status-rail-sample-look.zip](https://github.com/lee1985-cn/hermes-status-rail/releases/download/v0.9.4/hermes-status-rail-sample-look.zip)，
  五个 512×512 视频，每个状态一个，3 秒循环，附封面，CC0 授权），校验大小与 sha256 后装成一套叫
  「示例形象套」的形象（英文环境下叫 *Sample Look*，套名按后端语言定）。抽屉里仍保留同一个 zip 的链接（手动下载 → 解压 → 逐个上传五个视频）；再点一次
  是替换同一套，不会多出一套

### 待办台账（profile 本地集成点）

这**不是插件自带的功能**，而是给「自己已经有一份台账」的 profile 留的集成点：栏里显示的是那个
profile 自己的工具维护的内容，写也只走那套工具。全新的安装**什么都看不到**——没有块、没有侧栏入口、
没有页面。

路径都在当前 `<hermes home>` 下。**整页和侧栏入口**只看 `scripts/todo_ledger.py` 在不在；栏里的
摘要块还要 `memory/pending-tasks.md` 也在：

| 路径 | 是什么 |
|---|---|
| `memory/pending-tasks.md` | 一张 markdown 表，每条未结项一行，7 列：`ID \| 事项 \| 提出 \| 卡在谁 \| 状态 \| 最后核对 \| 下一步`。未结项以 `T<数字>` 开头，已结案是后面的 `- ✅ MM-DD T12 …` 行 |
| `scripts/todo_ledger.py` | 写入口。插件按文件路径在进程内把它加载成当前 profile 独有的模块（不把 profile 的 `scripts/` 目录塞进 `sys.path`），把它的 `BASE` / `LEDGER` / `UNDO` / `STATE` / `QUEUE` / `LOCK` 模块属性指到当前 profile 的 `memory/` 目录，然后调两个函数：`apply_action(tid, action)`（action 为 `done` / `postpone` / `undo` / `detail`）和 `add(title, who=..., state=..., next_=...)`（返回 `{id, title}`）。脚本 import 的同目录辅助文件（比如 `todo_card.py`）也从同一个 profile 的 `scripts/` 目录加载进这张隔离的模块图。卡片刷新、推送、轮换这些都属于那个脚本，插件一概不管 |

脚本在时，侧栏出现**待办台账**整页：按卡点分组、每行可完成 / 推迟 / 详情、已结案可撤销、可新建；
markdown 也在时，栏里再加摘要块（总数、按卡点分组计数、最老一条）。分组看「卡在谁」那一格
（里面写的是台账自己的词：**主人 / 我 / 上游 / 自动 / 条件**，`cron` 算「自动」，其他归「其他」），
分节标题随界面语言本地化（中文界面：主人 / 显示名 / 上游 / 自动 / 条件 / 已拍板）；新建表单里的
「卡在谁」下拉框给的是这几个中文值。
`我` 那一档显示的是插件的**显示名**（设置里的 `display_name`，默认 `Hermes`），所以换个名字栏里
也跟着换——台账里写「我」的行不会被强行叫成某个固定名字。

**已表态的行不进「主人」那一节**：状态那一格带 `✅` / `已拍板` / `已结案` 的行（例如「✅已拍板：不换」）
是主人已经定过、只留作记录的条目，单独归到最后一节「已拍板」，只给「结案归档 / 详情」两个按钮。
以前只按「卡在谁」分档，这类行会留在「等你拍板」区并带着「完成 / 推迟」——头行写着等你拍板 4 条、
四条却全标着已拍板，看着像逻辑坏了。这个判断前后端各有一份：老网关（还没重启）也不会显示错。

没有脚本时什么都不注册：没有整页、没有侧栏入口、没有摘要块。有脚本没 markdown 时整页仍会出现，
并提示台账缺失。插件不会替你建台账或脚本；它自己的快照放在自己的 plugin-data 目录下
（`state_file` 设置可以把快照挪走），插件设置存在 profile 的配置里。

## 它是怎么工作的

这个包里有三部分代码，分别由不同的进程加载（不折腾插件的话，你一辈子不用碰它们）：

| 部分 | 文件 | 跑在哪 | 干什么 |
|---|---|---|---|
| agent 部分 | `__init__.py` | Hermes 网关（Python） | 监听生命周期钩子，把状态写成一份 JSON 快照 |
| 界面部分 | `desktop/plugin.js` | 桌面 App / 浏览器（JavaScript） | 画那条栏：形象、状态、任务卡、台账块、上下文卡片、最近动作卡片——外加「待办台账」整页 |
| 接口部分 | `dashboard/plugin_api.py` | 网关的 Web 服务 | 把 `/state`、`/config`、`/session-stats`、头像素材和可选的 `/todos` 台账接口提供给界面 |

三者在「一份 JSON 文件 + 一个小 HTTP 接口」处对接——界面读不了磁盘也看不到钩子，agent 又不会画画，
所以快照就是那座桥。改动生效方式：`plugin_api.py` 要重启网关（路由在启动时挂载）；`desktop/plugin.js`
存盘热重载；`__init__.py` 要 `plugins disable` → `enable` 一次。

| 钩子 | 写入的状态 |
|---|---|
| `pre_llm_call` | `thinking`（新的一轮会把步数归零） |
| `pre_tool_call` | `working` / `creating`；`todo_list` 调用会更新任务卡 |
| `post_llm_call` | 一轮用了 ≥ 8 个工具写 `milestone`，否则写 `done` |
| `on_session_end` | `idle`（只在这 2 分钟没有别的写入时才写） |

写入落盘的同时广播给已连接的桌面/webapp；前端另外每 2 秒轮询一次
`GET /api/plugins/hermes-status-rail/state` 作为兜底。`GET /config` 返回解析后的设置，`GET /health` 报告状态文件和素材目录，
`GET /assets/<path>` 带越界拦截地提供素材。

### 栏位在哪

- **新版（redesign）壳（默认）**：这条栏是右侧统一侧面板的一个标签，和 Overview / Files / Review / Terminal 并列。
  它在**每次页面加载 / 应用启动**时都会被归位到 Overview 所在的分组（拖到别处刷新后会回来；面板内点
  `⌘K → Reload desktop plugins` 不会重跑当次启动已执行过的归位，要刷新页面）。
  如果旧布局里 Overview 还没和 Files / Review / Terminal 聚合成一组，升级后第一次点开右侧面板时可能仍是
  Overview 一列 + 状态栏一列——**再刷新一次页面**就会合并，之后稳定。
- **手机和窄窗口**：宽度低于 wide 断点时，右侧面板变成一张 sheet，sheet 顶部的标签条照搬该分组的标签——
  Overview 和这条栏都在里面；手机上打开右侧栏再点一下标签就能看到。
- **经典（classic）壳**：经典右栏，停在工作区旁边，且不会收进窄屏抽屉（`compact` 宽度下仍常驻）。
  从新版壳切到 `?shell=classic` 时，因为两者共用同一份布局存档，状态栏可能还留在工具标签组里——
  重置一次布局（Reset layout）即可回到工作区旁的独立右栏。
  两种壳下这个标签都是「只隐藏、不可关闭」：zone 菜单里是 Show/Hide，且不参与「关闭其他 / 关闭右侧」
  这类关闭操作——可以隐藏，但不能关掉。

### 任务卡什么时候显示

- 优先显示**当前会话自己**的任务卡（`tasks_by_session[当前会话]`），切会话就跟着换。
- 这一轮**全部完成之后卡片不会消失**：标题旁会出现「已完成」标记、计数显示 `6/6`，
  方便回头确认这一轮干了什么。只有超过 24 小时的旧计划才会收起。
- 只有当前会话**从来没有过**任务计划时，才显示「还没有任务计划」。
- 别人的计划（全局兜底）不会赖在你这儿：全部完成 60 秒后就收起。

### 上下文卡片

栏下部常驻的一张卡片（在最近动作卡片上面）。进度条和累计 tokens 直接来自桌面宿主的 `host.state.focusedUsage`——和自带
状态栏的上下文进度条读的是同一份实时 usage，不额外发 RPC；压缩次数和会话行来自插件自己的本地 `/session-stats` 路由，
卡片显示期间每 5 秒轮询一次（只读 `state.db` + 扫 `logs/agent.log*`，数据不离开本机）：

- **当前上下文** —— `context_used / context_max`（当前提示词压力 / 模型窗口）；后端标为估算时前面带 `~`。
- **占用进度条** —— 四舍五入的百分比；75% 以下蓝色，75% 起橙色，90% 起红色。
- **本会话累计** —— 这个会话累计 tokens（输入 + 缓存读写 + 输出）。
- **压缩次数** —— 本对话已发生的上下文压缩次数（如 `本对话压缩 3 次`），由插件自己数：`/session-stats`
  扫 `logs/agent.log` 及其轮转文件（`.1`、`.2` … 含 `.gz`）里的
  `agent.conversation_compression: context compression done: session=<id>` 行，跳过紧跟在该会话回滚 / 拆分失败
  WARNING 之后的那行 `done`，跨轮转文件重复出现的同一行只算一次；按 Hermes 自己的规则沿会话血缘汇总
  （父会话 `end_reason='compression'` 的 `parent_session_id` 链；`/new` 重置、分支、委派或
  `source='tool'` 子会话都算另一段对话）。计数以高水位记在
  `<hermes home>/plugin-data/hermes-status-rail/compressions.json`（保留最新 500 个会话），老日志轮转掉后
  计数不会往回缩。如果保留的最早日志晚于对话开始，或日志计数少于 `state.db` 里
  `messages._compressed_summary='1'` 的行数（原地压缩会覆盖同一行，会少算），取较大的那个并标成
  `约 N 次压缩（可能少算）`。宿主 `usage.compressions` 只当备用，两者取大值。和「本会话累计」同一行
  （没有 usage 数据时在「暂无数据」那一行）靠右显示；两边都没有数字时自动隐藏，不画假 0。
- **会话一行** —— `轮数 · 步数 · 时长`（如 `3 轮 · 137 步 · 25m`），由插件自己的
  `/session-stats` 接口从 profile 的会话库（`state.db`）读出：轮 = 用户消息数、步 = 工具调用数、
  时长在会话进行中实时走表，会话结束后停在 `ended_at`。新草稿还没有会话记录、或旧后端没有这个
  接口时，这一行自动隐藏。
- 鼠标悬停显示明细：输入、输出、缓存命中率、API 调用次数。

新建的草稿会话、或本进程里还没跑过一轮的续接会话没有这些数字，卡片显示 `—` /「暂无数据」，
不会画一个假的 0。卡片只做展示，不往 agent 里注入任何提醒。

插件自己不发网络请求、没有遥测、不需要任何凭据、也不起子进程——唯一例外是用户点「一键拉取示例形象包」
那一下：`POST /sample-pack` 去 github.com 拉那一个固定 Release 上的 zip（只走 https，跳到非 https 一律拒绝；整次请求 20 秒上限，含每一次重定向跳、读取有上限），
校验大小与 sha256 后装到 `<hermes home>/plugin-data/hermes-status-rail/media/sets/` 下，不往任何地方
发数据，不点按钮就不会有任何请求。它会往 Hermes 本地日志写诊断行
（info 级别，同一形态/会话 5 分钟只记一行，会话 id 截断到 12 字符）：桌面端 `POST /diag` 的能力
上报（插件版本、宿主原子是否可用、六个显示开关、聚焦会话 id 前缀）记 `client diag`；Context 卡调 `/session-stats`
命中/未命中记 `session-stats ok` / `session-stats miss`；某个日志文件解析失败（如坏 gzip）记
`compression log skipped: <文件名> (<异常类型>)` —— 都不会离开本机。`GET /session-stats`
只读打开 profile 的 `state.db`（会话行、用户消息数、压缩血缘 id、摘要行）并只读扫描
`logs/agent.log*`（明文或 gzip）里的上下文压缩行；还会在自己的数据目录写一份很小的计数缓存
`<hermes home>/plugin-data/hermes-status-rail/compressions.json`（会话 id → 日志里见过的最高压缩次数，
只在变大时写，保留最新 500 个）。台账集成启用时，它会在进程内
加载并运行 profile 自己的 `scripts/todo_ledger.py`（见「待办台账」）——那个脚本干什么（比如
联网刷新聊天卡片、在台账旁边写 `.todo-*.json` 状态文件），都以插件宿主进程的权限执行。

## 开发与本地验证

```bash
hermes plugins validate ~/.hermes/plugins/hermes-status-rail   # manifest / 钩子 / 安全 / 桌面面
hermes plugins doctor hermes-status-rail                       # 运行期加载与注册
```

### 测试

```bash
python3 -m unittest test_hooks                              # agent 半：钩子、快照、设置
cd dashboard && python3 -m unittest test_plugin_api test_sets test_sample_pack test_todos test_session_stats    # HTTP 接口：诊断/状态、形象套、示例形象包、待办台账、会话统计
node --test tests/desktop_shell.test.mjs                   # 界面半：壳检测、dock/collapsible、data-shell 变化重注册（替换 import 的离线测试，不用浏览器）
```

`test_hooks.py` 跑在临时 `HERMES_HOME` 上（模块的 `get_hermes_home` 被替换），不会碰到真实状态文件。
它钉的是「无辜重构也会悄悄搞坏」的那些点：`plugin.yaml` 声明的四个钩子必须就是实际注册的四个；
每个回调即使内部炸了也必须返回 `None`（`pre_tool_call` 是策略钩子，抛异常等于拦掉工具）；快照必须
带齐面板要读的每个键；任务计划的抓取、合并、清空要和卡片的预期一致。`dashboard/` 下的套件需要
`fastapi`（网关的 venv 里有）。

前端同样可以离线验证：把 `desktop/plugin.js` 的三个 import（`@hermes/plugin-sdk`、`react`、`react/jsx-runtime`）
改写到本地 stub，用纯文本 renderer 递归展开组件树，就能断言文案、计数、头像回落与任务卡的显示规则，
不需要登录面板、也不需要网关。

作者 [lee1985-cn](https://github.com/lee1985-cn)，与 Hermes agent「艾玛」协作开发。

## 从 `emma-rail`（0.2.x）迁移

插件改过名：id、仓库、API 路径、事件名、配置键、状态文件路径都成了 `hermes-status-rail`。旧 id 不能原地升级，
而且桌面开关是按 id 记的，所以：

```bash
hermes plugins install lee1985-cn/hermes-status-rail --enable
# 把 plugins.entries.emma-rail.settings 下的键复制到 plugins.entries.hermes-status-rail.settings
# 可选：cp plugin-data/emma-rail/state.json plugin-data/hermes-status-rail/state.json
hermes plugins disable emma-rail && hermes plugins remove emma-rail
```

然后到 **技能与工具 → 插件** 里打开 **Status Rail**，再 `⌘K → Reload desktop plugins`。
设置要在插件加载**之前**写好（或者之后 `disable` → `enable` 一次）：agent 部分只在加载时读一次配置。

## 许可

MIT，见 [LICENSE](LICENSE)。
