# Hermes Status Rail（状态栏）

给 [Hermes Agent](https://hermes-agent.nousresearch.com) 加一条**右侧常驻状态栏**：一个形象、一个实时状态
（思考 / 干活 / 创作 / 里程碑 / 完成）、一张由 agent 的 `todo_list` 驱动的**本轮任务卡**，以及一小段最近动作。
同一个插件包同时服务 **桌面 App** 和**浏览器 Webapp（:9120）**。

**[在 Hermes Desktop 里安装](hermes://plugin/install?repo=lee1985-cn/hermes-status-rail&enable=1)**

GitHub 会洗掉 `hermes://` 链接，复制下面这行粘到浏览器地址栏也行：

```
hermes://plugin/install?repo=lee1985-cn/hermes-status-rail&enable=1
```

![状态栏在 思考 / 干活 / 创作 / 完成 之间循环](docs/states.webp)

上图是出厂默认（动图，四个状态循环）：代码画的内置头像、英文文案、不带任何素材文件。
静态帧见 [docs/screenshot.webp](docs/screenshot.webp)，2:1 宣传横幅见 [docs/banner.webp](docs/banner.webp)。

**你能得到什么**：一个会跟着 agent 状态变的形象、一张由 `todo_list` 驱动的本轮任务卡、最近几条动作记录——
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

装好之后右侧会出现「Hermes / 助手」栏，标签页里可以拖到任意栏位。除此之外没有别的配置要做——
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
栏位永远不会因为缺文件而崩。`done` 和 `error` 复用 `idle` 的素材。

### 形象套 —— 多套形象，在栏里直接管

一套**形象套**＝一个角色或一身衣服的五个状态视频。形象套全在插件里管：点栏头右上角的**形象**，
上传、改名、切换、删除都在里面，不用改配置文件、不写绝对路径、不用手放文件。

- 存放：`<hermes 目录>/plugin-data/hermes-status-rail/media/sets/<id>/` + `index.json`
- 每个状态：一个视频（`mp4`/`webm`，≤ 80 MB）＋可选封面（`jpg`/`png`/`webp`，≤ 8 MB）
- 上传一套形象后 `avatar` 自动变成 `media`，不用再翻第二个开关
- **自动轮换**是整套整套地换，不是单个视频：每 N 分钟（默认 360）换到下一套。用时钟算当前是哪一套，
  所以每台设备同一时刻看到的是同一套，刷新页面也不会跳
- **不参加轮换**：每套右边有个轮换胶囊，点「参与轮换」变成「不轮换」就把它踢出循环，再点一下放回来。
  面板上显示轮换池大小（`轮换池 2/3`）。被排除的那套时钟永远不会选中，但手动切过去仍然可以；
  全部排除＝轮换没东西可换，退回最后一次手动选中的那套
- 没有形象套时，`media_dir` / `media_map` 照旧作为兜底，老配置不受影响

### 待办台账（可选）

如果这个 profile 有一份台账 `<hermes home>/memory/pending-tasks.md`（就是一张 markdown 待办表），
栏里会多一块：总数、几项等你拍板、最老的一条。点它打开完整的**待办台账**页（侧栏也有入口）：

- 每条未结项都带「卡在谁 / 状态 / 提了几天（超 7 天标 ⚠️）」
- 每行可**完成 / 推迟 / 详情**，已结案的可**撤销**，还能**新建待办**
- 所有改动都走这个 profile 的 `scripts/todo_ledger.py` —— 和命令行、聊天卡片是同一条写入口，
  所以台账、卡片、页面三边不会打架

没有台账就没有这个功能：栏里那块自己藏起来，页面直说「还没有台账」，插件不会替你建文件。
有台账但没有 `scripts/todo_ledger.py` 的 profile 是**只读**的：行和天数照常显示，所有按钮禁用，
页面顶部说明原因。

## 它是怎么工作的

这个包里有三部分代码，分别由不同的进程加载（不折腾插件的话，你一辈子不用碰它们）：

| 部分 | 文件 | 跑在哪 | 干什么 |
|---|---|---|---|
| agent 部分 | `__init__.py` | Hermes 网关（Python） | 监听生命周期钩子，把状态写成一份 JSON 快照 |
| 界面部分 | `desktop/plugin.js` | 桌面 App / 浏览器（JavaScript） | 画那条栏：形象、状态、任务卡、最近动作 |
| 接口部分 | `dashboard/plugin_api.py` | 网关的 Web 服务 | 把 `/state`、`/config` 和头像素材提供给界面 |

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

### 任务卡什么时候显示

- 优先显示**当前会话自己**的任务卡（`tasks_by_session[当前会话]`），切会话就跟着换。
- 这一轮**全部完成之后卡片不会消失**：标题旁会出现「已完成」标记、计数显示 `6/6`，
  方便回头确认这一轮干了什么。只有超过 24 小时的旧计划才会收起。
- 只有当前会话**从来没有过**任务计划时，才显示「还没有任务计划」。
- 别人的计划（全局兜底）不会赖在你这儿：全部完成 60 秒后就收起。

没有网络请求，没有遥测，不需要任何凭据。

## 开发与本地验证

```bash
hermes plugins validate ~/.hermes/plugins/hermes-status-rail   # manifest / 钩子 / 安全 / 桌面面
hermes plugins doctor hermes-status-rail                       # 运行期加载与注册
```

前端可以离线验证：把 `desktop/plugin.js` 的三个 import（`@hermes/plugin-sdk`、`react`、`react/jsx-runtime`）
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
