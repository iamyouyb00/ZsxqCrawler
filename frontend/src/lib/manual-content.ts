/**
 * 应用内使用手册的内容源。
 *
 * 这里是手册的唯一事实来源：`/manual` 页面（随 Next.js 静态导出打进
 * `frontend/out/`，最终打包进 `app.asar`，也就是 exe 内部）直接渲染这份数据。
 * `docs/使用手册.md` 只是对外索引，正文以应用内页面为准，避免两份内容各自漂移。
 *
 * 修改手册时请同步核对以下实现，避免文档与行为不一致：
 * - `backend/crawl_pacing.py`（采集节奏默认值与取值范围）
 * - `backend/image_blob_store.py`（图片压缩阈值）
 * - `electron/main.js`（菜单、托盘、快捷键）
 * - `frontend/src/app/*`（各页面实际功能与文案）
 */

export type ManualTone = 'info' | 'warn';

export type ManualBlock =
  | { type: 'p'; text: string }
  | { type: 'bullets'; items: string[] }
  | { type: 'steps'; items: string[] }
  | { type: 'table'; headers: string[]; rows: string[][] }
  | { type: 'note'; tone: ManualTone; text: string }
  | { type: 'code'; text: string };

export interface ManualSection {
  id: string;
  heading: string;
  blocks: ManualBlock[];
}

export interface ManualChapter {
  id: string;
  title: string;
  summary: string;
  sections: ManualSection[];
}

export const MANUAL_UPDATED_AT = '2026-11-30';

export const MANUAL_CHAPTERS: ManualChapter[] = [
  {
    id: 'start',
    title: '一、快速上手',
    summary: '安装、首次配置账号、跑通第一次采集',
    sections: [
      {
        id: 'start-install',
        heading: '1.1 安装与启动',
        blocks: [
          {
            type: 'table',
            headers: ['版本', '适用场景', '数据位置'],
            rows: [
              ['安装版 ZsxqCrawler-Setup-x.x.x.exe', '长期使用，有桌面快捷方式与开始菜单项', '安装目录（不可写时回退到用户数据目录）'],
              ['绿色版 ZsxqCrawler-x.x.x-portable.exe', '免安装、随身携带', 'exe 同级目录'],
            ],
          },
          {
            type: 'p',
            text: '安装版覆盖升级时不会清除本地数据；卸载也不会删除数据目录（需手动清理）。',
          },
          {
            type: 'note',
            tone: 'warn',
            text: '数据目录里保存着 Cookie 与全部采集数据。移动或清理前，先在「数据中心」确认当前数据目录路径，必要时先做一次导出备份。',
          },
        ],
      },
      {
        id: 'start-account',
        heading: '1.2 首次配置账号',
        blocks: [
          {
            type: 'p',
            text: '本工具通过知识星球网页版的 Cookie 认证，不需要填写群组 ID —— 加入的社群会自动读取。',
          },
          {
            type: 'steps',
            items: [
              '用浏览器登录知识星球网页版（wx.zsxq.com）。',
              '按 F12 打开开发者工具，切到 Network（网络）面板，刷新页面。',
              '点任意一条发往 api.zsxq.com 的请求，在请求头里复制完整的 Cookie 值（通常以 zsxq_access_token= 开头）。',
              '回到应用，进入「账号中心」，粘贴 Cookie 并保存。',
              '保存后账号会自动校验；「概览」页能看到社群数量即表示接入成功。',
            ],
          },
          {
            type: 'note',
            tone: 'info',
            text: '支持多个账号。账号中心可添加、删除、设为默认；每个社群会自动匹配能访问它的账号，匹配失败时回退到默认账号。',
          },
          {
            type: 'p',
            text: 'Cookie 会过期。出现「认证失败 / 401」提示时，重新获取并更新 Cookie 即可，无需重建数据库。',
          },
        ],
      },
      {
        id: 'start-first-crawl',
        heading: '1.3 跑通第一次采集',
        blocks: [
          {
            type: 'steps',
            items: [
              '进入「社群管理」，找到目标社群并点开进入社群详情。',
              '在右侧操作区点主按钮「首次完整归档」（本地无数据时显示此文案）。',
              '页面会自动切到「任务日志」标签，可实时查看进度。',
              '任务结束后回到「话题」标签，应能看到已入库的话题列表。',
            ],
          },
          {
            type: 'note',
            tone: 'info',
            text: '首次完整归档会从最新话题持续往历史翻页，直到没有更多数据，耗时与星球体量相关。想先小范围验证，可用「更多采集方式 → 按页数」只采几页。',
          },
        ],
      },
      {
        id: 'start-where',
        heading: '1.4 数据保存在哪里',
        blocks: [
          {
            type: 'table',
            headers: ['内容', '位置（相对数据目录）'],
            rows: [
              ['话题库 / 文件库 / 专栏库', 'output/databases/<群组ID>/zsxq_*.db'],
              ['图片二进制（BLOB）', '直接存在上述三库内'],
              ['下载的文件', 'output/databases/<群组ID>/downloads/'],
              ['专栏视频与附件', 'output/databases/<群组ID>/column_videos、column_downloads/'],
              ['业务日志', 'output/logs/YYYY/MM/DD/app.log、debug.log、error.log'],
              ['单任务日志', 'output/logs/YYYY/MM/DD/tasks/<task_id>.log'],
              ['应用配置', 'config.toml（含 Cookie 与采集节奏）'],
              ['账号库', 'accounts.json'],
              ['授权信息', 'licenses.db'],
              ['定时配置与记录', 'schedule.toml、schedule_runs.json'],
            ],
          },
          {
            type: 'p',
            text: '菜单 File → Open Local Database Folder（Ctrl+Shift+D）可直接用资源管理器打开数据库目录；侧边栏和「数据中心」里的数据目录路径也可以点击打开。',
          },
        ],
      },
    ],
  },
  {
    id: 'navigation',
    title: '二、界面导航',
    summary: '七个一级入口各自负责什么',
    sections: [
      {
        id: 'nav-items',
        heading: '2.1 左侧导航',
        blocks: [
          {
            type: 'table',
            headers: ['入口', '用途'],
            rows: [
              ['概览', '本地话题总数、最新话题时间、近期任务与「数据未推进」提醒'],
              ['社群管理', '已接入社群列表，进入详情、导出或删除本地数据'],
              ['采集中心', '快速采集、任务中心、定时任务配置与运行日志'],
              ['数据中心', '导入、导出、备份、导入报告与存储管理'],
              ['账号中心', 'Cookie 账号的添加、删除、设为默认'],
              ['系统设置', '常规与桌面集成、采集设置、下载设置、高级工具（MCP）'],
              ['授权与关于', '授权状态、机器码、功能范围与版本信息'],
            ],
          },
          {
            type: 'note',
            tone: 'info',
            text: '窗口较窄时左侧导航会收起，页面底部的「用户协议 / 隐私政策 / 开源组件许可 / 使用手册」链接仍可用。',
          },
        ],
      },
      {
        id: 'nav-topbar',
        heading: '2.2 顶栏与状态',
        blocks: [
          {
            type: 'bullets',
            items: [
              '右上角的授权徽标显示当前版本类型（试用版 / 个人版 / 专业版 / 团队版），点击可进入授权页。',
              '授权过期或试用剩余不足 7 天时，顶栏下方会出现黄色提醒条，但数据仍可查看。',
              '侧边栏底部的「服务状态」用于确认本机后端服务是否正常；显示「异常」通常意味着后端进程未启动。',
            ],
          },
        ],
      },
    ],
  },
  {
    id: 'groups',
    title: '三、社群管理',
    summary: '查看、筛选、导出与清理',
    sections: [
      {
        id: 'groups-list',
        heading: '3.1 社群列表',
        blocks: [
          {
            type: 'bullets',
            items: [
              '卡片显示封面、名称、群主、付费状态、话题数与本地存储占用。',
              '「已过期」「即将过期」「免费」等徽标来自账号侧的订阅信息。',
              '来源标签区分「账号」「本地」或两者兼有 —— 仅有本地表示 Cookie 已失效但数据仍在。',
              '顶部工具栏支持搜索、按状态筛选与「刷新本地社群」重扫目录。',
            ],
          },
          {
            type: 'note',
            tone: 'info',
            text: '即使账号 Cookie 全部失效，本地已采集的数据依然可以浏览、搜索和导出。',
          },
        ],
      },
      {
        id: 'groups-actions',
        heading: '3.2 导出与删除',
        blocks: [
          {
            type: 'bullets',
            items: [
              '「导出」把该社群打包成带 manifest.json 的 ZIP，可在另一台机器导入。',
              '「删除本地数据」会移除该社群的数据库、下载文件与图片缓存，不可恢复。',
              '存在运行中任务时，删除会被拒绝（409），需先停止任务。',
            ],
          },
          {
            type: 'note',
            tone: 'warn',
            text: '删除前建议先导出备份：删除不可撤销，且不会进回收站。',
          },
        ],
      },
    ],
  },
  {
    id: 'group-detail',
    title: '四、社群详情页',
    summary: '六个标签 + 右侧三类操作',
    sections: [
      {
        id: 'detail-tabs',
        heading: '4.1 六个标签',
        blocks: [
          {
            type: 'table',
            headers: ['标签', '内容'],
            rows: [
              ['概览', '本地话题数、最新话题时间、本地文件数、数据状态'],
              ['话题', '话题列表与详情、搜索、标签筛选、本地收藏、导出 PDF / Word'],
              ['文件与图片', '文件记录与下载状态、图片入库统计与缓存'],
              ['采集设置', '该社群的采集节奏与专栏采集选项'],
              ['统计', '话题/文件/图片等统计与最近任务'],
              ['任务日志', '该社群的任务列表与实时日志'],
            ],
          },
          {
            type: 'p',
            text: '「话题」标签支持按标签（tag）筛选、「只看本地收藏」与「只看精华主题」。本地收藏仅写入本地数据库，与知识星球平台自带的收藏功能互不影响。',
          },
          {
            type: 'bullets',
            items: [
              '精华主题：由平台标记（digested=true），本地通过「采集精华」按钮按 scope=digests 逐页拉取，入库后可在左侧「只看精华主题」按钮一键筛选，角标显示本地精华条数。',
              '平台对 scope=digests 会间歇性返回 1059，任务内置按页退避重试，不会一遇风控就整轮放弃。',
              '社群有专栏时，标题下方会出现「专栏」入口，进入专栏页后可按「必看」筛选。',
            ],
          },
        ],
      },
      {
        id: 'detail-actions',
        heading: '4.2 右侧操作区',
        blocks: [
          {
            type: 'p',
            text: '右侧按三类组织，随本地数据状态动态切换主按钮：',
          },
          {
            type: 'bullets',
            items: [
              '采集：主按钮在无数据时显示「首次完整归档」，已有数据时显示「获取最新更新」；次按钮「继续采集更早历史」；「更多采集方式」收拢按页数、按时间范围、补采疑似断层、指定话题。',
              '下载：「更多下载方式」收拢按时间范围、按下载量、仅更新列表、重试失败、指定文件。',
              '资源管理：图片入库、图片缓存、文件库重置、话题库重置。',
            ],
          },
          {
            type: 'note',
            tone: 'info',
            text: '同一社群同时只允许一个采集/下载任务，重复创建会返回 409；任务可暂停、继续或停止。',
          },
        ],
      },
      {
        id: 'detail-export',
        heading: '4.3 导出话题文档（PDF / Word）',
        blocks: [
          {
            type: 'p',
            text: '「话题」标签上方的「导出」按钮可把话题导出为文档，先选格式再选范围：',
          },
          {
            type: 'table',
            headers: ['格式', '特点', '图片'],
            rows: [
              ['PDF', '纯文本排版，便于分享或直接打印', '不支持'],
              ['Word (.docx)', '可用 Office/WPS 继续编辑，可嵌入图片', '可选（默认开启）'],
            ],
          },
          {
            type: 'bullets',
            items: [
              '范围支持「选中话题」「最新前 N 个」「全部话题」，当前搜索词与标签筛选会同时生效。',
              '可选是否包含话题下的回答与评论。',
              'Word 支持「把话题中的图片一并导出」，图片直接嵌进文档，不需要额外目录。',
              '话题数较多时会自动转为后台任务，完成后自动下载。',
            ],
          },
          {
            type: 'note',
            tone: 'info',
            text: '图片优先读取已入库的数据库图片，未入库的才临时下载。因此先执行「图片入库」再导出 Word，速度更快且不会因外链过期而缺图。图片缺失只会跳过该图，不影响其余正文。',
          },
        ],
      },
    ],
  },
  {
    id: 'crawl',
    title: '五、采集方式',
    summary: '五种模式的区别、精华与必看、选用建议',
    sections: [
      {
        id: 'crawl-modes',
        heading: '5.1 五种采集模式',
        blocks: [
          {
            type: 'table',
            headers: ['模式', '行为', '适用场景'],
            rows: [
              ['首次完整归档', '从最新往历史持续翻页直到无更多数据', '第一次为某个社群建档'],
              ['获取最新更新', '抓取新话题直到「整页都已存在」的收敛点', '日常增量更新'],
              ['继续采集更早历史', '从库中最老话题时间继续往更早翻页', '补齐早期内容'],
              ['增量采集（按页数）', '从当前衔接点补指定页数', '控制单次请求量'],
              ['按时间区间', '按最近 N 天或自定义起止日期采集', '补采特定时间段'],
            ],
          },
          {
            type: 'note',
            tone: 'info',
            text: '「获取最新更新」会跳过已入库话题，只同步评论数与新增图片，不重写正文，因此重复执行成本很低。',
          },
        ],
      },
      {
        id: 'crawl-extra',
        heading: '5.2 断层补采与指定话题',
        blocks: [
          {
            type: 'bullets',
            items: [
              '补采疑似断层：先扫描本地话题时间轴，找出超过阈值的空档（默认 72 小时），再针对选中的空档按时间区间补采。',
              '指定话题：直接输入话题 ID 采集单条话题，适合修正个别遗漏。',
              '单个话题还可以在「话题」标签里手动「刷新」，从服务器重新拉取最新正文与评论。',
            ],
          },
        ],
      },
      {
        id: 'crawl-verify',
        heading: '5.3 采集后的自动校验',
        blocks: [
          {
            type: 'p',
            text: '每次采集结束，系统会对比「采集前」与「采集后」的本地最新话题时间：',
          },
          {
            type: 'bullets',
            items: [
              '时间推进：正常完成。',
              '时间未推进：任务结果与日志会带警告，概览页也会汇总提醒 —— 通常意味着确实没有新内容，或接口返回异常。',
              '时间回退：提示数据可能来自旧库，建议核对数据目录。',
            ],
          },
          {
            type: 'note',
            tone: 'warn',
            text: '看到「最新话题时间未推进」不要立即重复刷采集，先确认该社群确实有新内容，避免无谓请求触发平台限流。',
          },
        ],
      },
      {
        id: 'crawl-columns',
        heading: '5.4 精华主题与必看专栏',
        blocks: [
          {
            type: 'p',
            text: '这两个入口对应平台的两套「官方精选」，都只能读、不能写回平台：',
          },
          {
            type: 'table',
            headers: ['能力', '数据来源', '如何采集 / 标记'],
            rows: [
              ['精华主题', '平台 topics?scope=digests，返回话题带 digested=true', '社群详情页左侧「采集精华」；采集后「只看精华主题」可筛选'],
              ['必看专栏', '平台没有过滤接口，只能本机标记', '专栏页「设置必看专栏」勾选保存，再按「必看」筛选'],
            ],
          },
          {
            type: 'bullets',
            items: [
              '精华采集按 end_time 向前翻页，单页不足 20 条即结束，并限制最大翻页数，避免平台异常时无限循环。',
              '精华话题走常规入库链路，同样进入话题库、参与图片入库，可与普通话题一起搜索、导出。',
              '必看标记保存在专栏库的 is_must_read 列，重新采集专栏走 upsert，只会刷新名称与文章数，不会抹掉标记。',
              '「设置必看专栏」是整体覆盖：取消勾选的专栏会被清掉；未采集到的专栏计入 missing，不会被凭空创建。',
            ],
          },
          {
            type: 'note',
            tone: 'info',
            text: '精华主题数通常远小于全量话题，适合先跑一次「采集精华」快速拿到社群的高价值内容；必看专栏属于阅读整理，不影响采集任务。',
          },
        ],
      },
    ],
  },
  {
    id: 'download',
    title: '六、文件下载',
    summary: '收集、下载与节奏控制',
    sections: [
      {
        id: 'dl-flow',
        heading: '6.1 收集与下载是两步',
        blocks: [
          {
            type: 'steps',
            items: [
              '「收集文件列表」把星球里的文件元数据（名称、大小、下载次数）写入文件库。',
              '「下载文件」按文件库中的记录逐个获取直链并落地到本地。',
            ],
          },
          {
            type: 'bullets',
            items: [
              '已存在且大小一致的文件会被跳过，不会重复下载。',
              '下载先写 .part 临时文件，校验大小通过后才原子替换，中断不会损坏已有文件。',
              '远端文件名会经过净化（去路径、过滤非法字符、处理 Windows 保留名），同名不同文件会追加 ID 后缀避免互相覆盖。',
            ],
          },
        ],
      },
      {
        id: 'dl-modes',
        heading: '6.2 下载方式',
        blocks: [
          {
            type: 'table',
            headers: ['方式', '说明'],
            rows: [
              ['按时间范围', '只下载指定时间窗内收集到的文件'],
              ['按下载量（排序）', '按下载次数或创建时间排序后取前 N 个'],
              ['仅更新列表', '只收集元数据，不落地文件'],
              ['重试失败', '只处理状态为失败的文件'],
              ['指定文件', '直接给出文件 ID 列表'],
              ['单文件', '在文件列表中对某一条点下载'],
            ],
          },
        ],
      },
      {
        id: 'dl-pacing',
        heading: '6.3 下载节奏',
        blocks: [
          {
            type: 'p',
            text: '「系统设置 → 下载设置」提供三档快速配置，也可自定义：',
          },
          {
            type: 'table',
            headers: ['档位', '下载间隔', '长休眠', '每批文件数'],
            rows: [
              ['快速', '15–30 秒', '30 秒 – 1 分钟', '30'],
              ['标准', '30 秒 – 1 分钟', '1–3 分钟', '15'],
              ['安全', '1–3 分钟', '3–5 分钟', '5'],
            ],
          },
          {
            type: 'note',
            tone: 'warn',
            text: '间隔过短容易触发平台限流。文件多时优先选「安全」，让它后台慢慢跑。',
          },
        ],
      },
    ],
  },
  {
    id: 'images',
    title: '七、图片处理',
    summary: '入库到 SQLite 与本地缓存',
    sections: [
      {
        id: 'img-blob',
        heading: '7.1 图片入库（数据库 BLOB）',
        blocks: [
          {
            type: 'bullets',
            items: [
              '采集到的图片可保存进各群的 SQLite（话题库 / 文件库 / 专栏库），前端优先从数据库读取，不依赖外链。',
              '仅当原图大于 3MB 时才尝试转 WebP（q90 视觉无损），小于等于 3MB 原样入库，避免小图转码反而变大。',
              '动图（GIF / 动画 WebP）跳过压缩，保留动画。',
              '连续失败达到阈值（默认 3 次）会标记为不可恢复并跳过；风控拦截不计入失败次数。',
              '采集完成后会自动触发一次入库（单次上限 300 张），也可在「资源管理」手动补入库或「重试跳过图片」。',
            ],
          },
          {
            type: 'note',
            tone: 'info',
            text: '外链图片带有签名过期时间。超过有效期后原链会失效，需要用「刷新话题」重新获取新链接再入库。',
          },
        ],
      },
      {
        id: 'img-cache',
        heading: '7.2 图片缓存',
        blocks: [
          {
            type: 'p',
            text: '除数据库 BLOB 外，还可在社群目录的 images 子目录保留一份文件缓存。缓存可随时清空（「资源管理 → 清空图片缓存」），清空不影响已入库的 BLOB。',
          },
        ],
      },
    ],
  },
  {
    id: 'schedule',
    title: '八、定时采集',
    summary: '按时间段自动采集与下载',
    sections: [
      {
        id: 'schedule-config',
        heading: '8.1 配置方式',
        blocks: [
          {
            type: 'p',
            text: '入口在「采集中心 → 定时任务」或社群详情页的「定时采集」。配置项包括：',
          },
          {
            type: 'bullets',
            items: [
              '每天多个时间段，支持跨午夜（例如 22:00–02:00）。',
              '每个时段内按随机分钟间隔触发，可设最小/最大值。',
              '可选参与采集的社群，以及是否同时下载。',
              '可设置每个时段最多执行次数。',
              '「保留采集日志」开启后，每次执行记一条日志（保留最近一周）。',
            ],
          },
        ],
      },
      {
        id: 'schedule-behavior',
        heading: '8.2 运行行为',
        blocks: [
          {
            type: 'bullets',
            items: [
              '启用状态与统计次数跨重启保留，重启后自动恢复，无需重新开启。',
              '"停止本时段（当日）"只跳过当天当前时段，次日自动恢复。',
              '认证失败（401/403）会立即中止本时段并保留重试机会，不会无意义重试。',
              '空采不消耗时段配额，会在窗口内按间隔重试。',
            ],
          },
          {
            type: 'note',
            tone: 'info',
            text: '配合「系统托盘」使用最省心：最小化后窗口收进托盘，定时任务继续在后台跑。',
          },
        ],
      },
    ],
  },
  {
    id: 'import-export',
    title: '九、数据导入与导出',
    summary: '迁移、备份与冲突策略',
    sections: [
      {
        id: 'export',
        heading: '9.1 导出',
        blocks: [
          {
            type: 'bullets',
            items: [
              '单一导出：可多选社群，逐个打包。',
              '全量导出：打包整个 output 目录。',
              '均为后台任务 + 进度轮询，完成后自动下载，避免大包请求超时。',
              'ZIP 内含 manifest.json，使用内置 zipfile 压缩，不依赖外部压缩软件。',
            ],
          },
        ],
      },
      {
        id: 'import',
        heading: '9.2 导入',
        blocks: [
          {
            type: 'p',
            text: '导入前会先解析数据包并展示逐社群预览与冲突列表，再选择冲突策略：',
          },
          {
            type: 'table',
            headers: ['策略', '行为'],
            rows: [
              ['跳过', '本地已存在的社群保持不动'],
              ['覆盖', '删除本地同名社群后整包写入（先做备份）'],
              ['合并', '按主键增量合并，冲突行以导入包为准'],
            ],
          },
          {
            type: 'bullets',
            items: [
              '导入会生成逐社群报告（保留最近 50 次），可在「数据中心 → 导入报告」查看明细与备份路径。',
              '覆盖与合并前会自动备份原目录，失败时自动回滚。',
              '桌面端通过原生文件对话框按本地路径读取，避免 GB 级数据经 HTTP 上传；网页端回退为上传。',
            ],
          },
          {
            type: 'note',
            tone: 'warn',
            text: '导入包可能包含完整采集内容与账号信息，分享前请先确认其中没有敏感数据。',
          },
        ],
      },
    ],
  },
  {
    id: 'pacing',
    title: '十、采集节奏设置',
    summary: '间隔、长休眠与轻量同步窗口',
    sections: [
      {
        id: 'pacing-values',
        heading: '10.1 参数与范围',
        blocks: [
          {
            type: 'p',
            text: '「系统设置 → 采集设置」写入 config.toml 的 [crawl] 段。话题翻页、评论翻页、文件列表、图片入库全部按这里的节奏请求，改完立即生效，无需重启。',
          },
          {
            type: 'table',
            headers: ['参数', '默认值', '允许范围', '含义'],
            rows: [
              ['请求间隔', '2–5 秒', '0.1–60 秒', '每次请求前的随机等待'],
              ['长休眠间隔', '180–300 秒', '60–7200 秒', '每满一批后的额外休息'],
              ['每批页数', '15', '5–50', '连续请求多少页后触发长休眠'],
              ['轻量同步天数', '5', '1–365', '增量同步只处理最近 N 天内的话题'],
            ],
          },
          {
            type: 'note',
            tone: 'info',
            text: '「轻量同步天数」直接影响每轮增量采集的工作量：库里话题越多，这个窗口越应保持较小值，避免每轮都回扫全部历史。',
          },
        ],
      },
      {
        id: 'pacing-advice',
        heading: '10.2 调参建议',
        blocks: [
          {
            type: 'bullets',
            items: [
              '出现频繁重试或 1059（风控）时：调大请求间隔与长休眠，或减小每批页数。',
              '首次完整归档前一晚挂着跑：用「安全」档，接受较慢速度换取稳定。',
              '日常增量：保持默认即可，轻量同步窗口 3–7 天足够。',
            ],
          },
        ],
      },
    ],
  },
  {
    id: 'data-dir',
    title: '十一、数据目录与备份',
    summary: '路径、迁移与清理',
    sections: [
      {
        id: 'data-dir-path',
        heading: '11.1 路径规则',
        blocks: [
          {
            type: 'bullets',
            items: [
              '安装版：默认在安装目录；不可写时自动回退到系统用户数据目录。',
              '绿色版：exe 同级目录，方便整目录拷走。',
              '可用环境变量 ZSXQ_DATA_DIR 显式指定数据目录。',
              '侧边栏底部与「数据中心」都会显示当前真实路径，以那里为准。',
            ],
          },
        ],
      },
      {
        id: 'data-dir-backup',
        heading: '11.2 备份与迁移',
        blocks: [
          {
            type: 'steps',
            items: [
              '在「数据中心」执行「全量导出」，得到带 manifest.json 的 ZIP。',
              '把 ZIP 拷到目标机器，在目标机器的新应用里「导入」并选择合适策略。',
              '或者直接整目录复制数据目录，再用「刷新本地社群」重建索引。',
            ],
          },
          {
            type: 'note',
            tone: 'warn',
            text: '直接复制目录前先关闭应用，避免复制到一半的 SQLite WAL 文件导致库损坏。',
          },
        ],
      },
      {
        id: 'data-dir-reset',
        heading: '11.3 重置',
        blocks: [
          {
            type: 'p',
            text: '「数据中心」提供重置全部本地数据的能力，会清除 output、config.toml、accounts.json 与任务状态。该操作不可恢复，且要求先停止所有运行中的任务。',
          },
        ],
      },
    ],
  },
  {
    id: 'mcp',
    title: '十二、MCP 数据分析',
    summary: '让 AI 客户端直接查询本地数据',
    sections: [
      {
        id: 'mcp-config',
        heading: '12.1 接入方式',
        blocks: [
          {
            type: 'steps',
            items: [
              '进入「系统设置 → 高级工具」，点开 MCP 提示词。',
              '复制生成的提示词，粘贴给你使用的 AI 客户端（如 Claude Code / Codex 等）。',
              'AI 会按提示把 zsxq_mcp.py 注册为本地 stdio MCP 服务。',
            ],
          },
          {
            type: 'bullets',
            items: [
              'MCP 服务只读访问本地 SQLite，不会改动采集数据。',
              '默认自动从数据目录的 output 中查找数据库，也可在提示词里指定某群库。',
            ],
          },
          {
            type: 'note',
            tone: 'info',
            text: '该能力面向进阶用法，普通采集/下载不需要配置 MCP。',
          },
        ],
      },
    ],
  },
  {
    id: 'desktop',
    title: '十三、桌面集成',
    summary: '菜单、托盘与开机自启',
    sections: [
      {
        id: 'desktop-menu',
        heading: '13.1 菜单与快捷键',
        blocks: [
          {
            type: 'table',
            headers: ['菜单项', '作用'],
            rows: [
              ['File → Open Local Database Folder（Ctrl+Shift+D）', '用资源管理器打开数据库目录'],
              ['File → Auto Start at Login', '开机自动启动（Windows / macOS）'],
              ['File → Quit', '退出应用（含后台后端进程）'],
              ['Help → About', '版本、数据目录、数据库目录'],
              ['Help → 使用手册', '打开本手册'],
              ['Help → 用户协议 / 隐私政策 / 开源组件许可', '在应用内打开对应页面'],
            ],
          },
        ],
      },
      {
        id: 'desktop-tray',
        heading: '13.2 系统托盘',
        blocks: [
          {
            type: 'bullets',
            items: [
              '点最小化按钮会隐藏窗口到托盘，任务栏不再显示图标。',
              '单击托盘图标可显示/隐藏窗口；右键菜单提供 Show Window 与 Quit。',
              '关闭窗口时会先确认，避免误关正在运行的任务。',
            ],
          },
        ],
      },
    ],
  },
  {
    id: 'faq',
    title: '十四、常见问题',
    summary: '故障现象与处理办法',
    sections: [
      {
        id: 'faq-network',
        heading: '14.1 采集与认证',
        blocks: [
          {
            type: 'table',
            headers: ['现象', '处理建议'],
            rows: [
              ['提示认证失败 / 401 / 403', 'Cookie 已过期，重新获取并在账号中心更新'],
              ['采集一直重试、日志出现 1059', '触发平台风控，调大采集间隔与长休眠，暂停一段时间再试'],
              ['采集完成但最新话题时间未推进', '先确认该社群确实有新内容；无新内容属正常'],
              ['社群列表为空但本地有数据', '点「刷新本地社群」重扫目录；账号侧无权限时仍可浏览本地数据'],
            ],
          },
        ],
      },
      {
        id: 'faq-download',
        heading: '14.2 下载与其他',
        blocks: [
          {
            type: 'table',
            headers: ['现象', '处理建议'],
            rows: [
              ['文件全部失败', '检查 Cookie 是否失效、网络是否可访问 file.zsxq.com'],
              ['视频下载失败', '专栏视频依赖 ffmpeg；未安装时会保存 m3u8 链接供手动下载'],
              ['页面点不动、长时间转圈', '看侧边栏「服务状态」是否异常；异常时重启应用'],
              ['磁盘占用过大', '清理不需要社群的本地数据，或清空图片缓存（不影响已入库 BLOB）'],
              ['导入后数据没变化', '查看「导入报告」，确认策略是否为「跳过」'],
            ],
          },
          {
            type: 'note',
            tone: 'info',
            text: '排查时优先看 output/logs 下当天的 error.log 与 tasks/<task_id>.log，任务日志里通常有具体错误码。',
          },
        ],
      },
    ],
  },
];