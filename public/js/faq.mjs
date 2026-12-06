/* Copilot 的离线知识：未配置大模型时，这个页面完全靠这些固定内容工作。

   每条 FAQ 都是「一句问题 + 一段能照着做的回答 + 直达按钮」，
   不做语义理解，只按关键词做包含匹配——目标是新手输入「导入」「备份」也能立刻找到那一条。
   links 里的 hash 都是应用内路由，点了直接过去。 */

export const QUICK_START = [
  {
    title: '导入文献',
    desc: '把 PDF 拖进虚线框，或粘 DOI 抓题录。',
    cta: '去导入',
    hash: '#/new'
  },
  {
    title: '整理分类',
    desc: '左侧栏建分类文件夹，单篇或批量移动。',
    cta: '回文献库',
    hash: '#/'
  },
  {
    title: '查找文献',
    desc: '关键词、#标签、作者/年份字段限定。',
    cta: '去搜索',
    hash: '#/search'
  },
  {
    title: '导出引用',
    desc: '详情页引用面板：GB/T 7714、BibTeX。',
    cta: '看手册',
    hash: '#/guide'
  }
]

export const FAQ_GROUPS = [
  {
    name: '导入与入库',
    items: [
      {
        q: '怎么把下载好的 PDF 导进来？',
        a: '点右上角工具栏「＋ 新增文献」（快捷键 N，或地址栏 #/new），把 PDF 拖进虚线框，可一次拖多篇。每篇会生成一张表单，核对标题、作者、年份后点「导入这篇」或「全部导入」即可；题录识别不全也可以手动改。',
        keywords: ['导入', 'pdf', '拖', '新建', '添加', '入库', '快捷键'],
        links: [{ label: '去导入', hash: '#/new' }]
      },
      {
        q: '粘贴 DOI 没反应、抓不到题录？',
        a: '先确认 DOI 完整（形如 10.1021/jacs.0c01234）。出版社接口偶尔限流，可以过一会儿再试；也可以先手动填写题录，或把 PDF 拖进来让系统解析。',
        keywords: ['doi', '抓取', '题录', '失败', '没反应', '元数据'],
        links: [{ label: '去新建', hash: '#/new' }]
      },
      {
        q: '已经有一堆 PDF 放在文件夹里，能批量识别吗？',
        a: '把 PDF 放进 data/article/papers/ 的分类子目录，再到「设置 → 资产与备份 → 原文与补充材料」点「重新扫描」。文件会按目录就地入库，根目录的 PDF 归入未分类；也可以到 #/new 一次多选拖入。',
        keywords: ['批量', '扫描', '目录', '文件夹', '已有', '导入'],
        links: [{ label: '去设置', hash: '#/settings?panel=assets-pdf' }]
      },
      {
        q: '怎么连接 EndNote 文献库（.enl）并自动同步？',
        a: '点左侧栏「EndNote → 管理」（或「设置 → 资产与备份 → EndNote 文献库」），把 .enl 拖入导入框、点「浏览…」多选，或粘贴文件/文件夹路径后点「连接」。连接后直接读取 EndNote 原位 PDF（不重复复制），分组与新增题录自动同步，也可点「立即同步」或「重新定位」。想从本库反向新建库，在列表或详情页点「新建 EndNote 库」（需先退出 EndNote 桌面程序）。',
        keywords: ['endnote', 'enl', '连接', '同步', '分组', '文献库', '建库', 'enw', '导入'],
        links: [{ label: '管理 EndNote', hash: '#/settings?panel=endnote' }]
      },
      {
        q: '导入后摘要是空的，怎么办？',
        a: '有些出版社（ACS 全系、Nature、部分 Wiley/RSC）不向 Crossref 交摘要。到「设置 → API服务 → 学术检索来源（OpenAlex）」点「为缺失的摘要重新抓取」，它会按「PDF 本地抽取 → OpenAlex」的顺序补，只补空的，不动你已经有的内容。',
        keywords: ['摘要', '空', '补摘要', 'openalex', '没有摘要'],
        links: [{ label: '去补摘要', hash: '#/settings?panel=api-sources' }]
      }
    ]
  },
  {
    name: '分类与整理',
    items: [
      {
        q: '怎么新建、重命名、删除分类文件夹？',
        a: '分类对应 data/article/papers/ 下的实际目录。左侧栏「＋」新建子目录，「⚙」打开管理器。重命名会同步修改磁盘目录；删除分类会将其中的原文 PDF 和文献移到上一级。',
        keywords: ['分类', '文件夹', '新建', '重命名', '改名', '删除', '目录'],
        links: [{ label: '回文献库', hash: '#/' }, { label: '看手册 3.2', hash: '#/guide' }]
      },
      {
        q: '怎么改某一篇文献的分类？',
        a: '三个入口任选：① 列表每行最左边（星标右边）的文件夹按钮；② 卡片底部那个文件夹胶囊；③ 打开文献详情页，「文献信息」里的「分类」。点开后在目录树里选一个即可，弹窗里也能直接新建。',
        keywords: ['改', '分类', '移动', '单篇', '归属', '文件夹'],
        links: [{ label: '回文献库', hash: '#/' }]
      },
      {
        q: '怎么一次移动很多篇文献？',
        a: '在文献列表勾选文献或点「全选」，再点选择栏里的「移动到目录」并确认。完成后会提示移动了几篇，侧栏计数和列表自动刷新。',
        keywords: ['批量', '移动', '多篇', '一起', '分类'],
        links: [{ label: '回文献库', hash: '#/' }]
      }
    ]
  },
  {
    name: '检索',
    items: [
      {
        q: '怎么按标签找文献？',
        a: '顶部搜索框输入 # 会出现标签联想，选一个即可；也可以直接写 #钙钛矿。列表页的筛选条上也有标签 chips，点一下就是同一个筛选。',
        keywords: ['标签', 'tag', '#', '筛选', '检索'],
        links: [{ label: '去搜索', hash: '#/search' }]
      },
      {
        q: '怎么按作者、年份、期刊限定？',
        a: '用字段前缀：author:、year:、venue:，可以组合，例如 author:李雷 AND year:2024。支持 AND / OR / NOT（中文可写 与 / 或 / 非），引号里的短语会整体匹配。',
        keywords: ['作者', '年份', '期刊', '字段', 'author', 'year', 'venue', '布尔'],
        links: [{ label: '去搜索', hash: '#/search' }]
      },
      {
        q: '搜不到正文里的词，怎么办？',
        a: '在搜索页把检索范围从「题录」切到「PDF 全文正文」，同时这篇文献要先有可读正文：详情页点过「提取全文」，或导入 PDF 时已自动解析。扫描版 PDF 需要先做文字识别。',
        keywords: ['全文', '正文', '搜不到', '提取', 'pdf', '扫描件'],
        links: [{ label: '去搜索', hash: '#/search' }]
      }
    ]
  },
  {
    name: '阅读与加工',
    items: [
      {
        q: 'AI 总结 / 对话为什么是灰的？',
        a: '这两项需要大模型：到「设置 → API服务 → 大模型」在服务商目录中添加或编辑服务商（预设 DeepSeek、Claude、OpenAI、Gemini、Kimi、通义千问、本地 Ollama），填好 API Key 并测试连接。未配置时，检索、分类、横向对比、图表、导出都不受影响。',
        keywords: ['ai', '总结', '对话', '灰', '大模型', 'key', '配置', '服务商'],
        links: [{ label: '配置大模型', hash: '#/settings?panel=api-ai' }]
      },
      {
        q: '怎么用 PDF 全文翻译？MinerU 要怎么配？',
        a: '打开文献详情页，在左侧 PDF 栏点「全文翻译」（已译过显示「全文重译」），完成后在 PDF 标签内切换「原文 / 翻译」，也支持工具栏「框选重译」，并自动保护公式与 μM/mM 等科学单位。需先配置大模型；再到「设置 → API服务 → MinerU API」填入 mineru.net 的 Token 可获得精准分栏与图注/参考文献分离（原文未变时自动复用解析缓存；点 ⋮ →「重新解析并翻译」强制重传，未配 Token 自动退回本地 PyMuPDF 解析）。',
        keywords: ['翻译', '全文翻译', '全文重译', '译文', '框选重译', 'mineru', '版面', '解析', 'pdf', '对照', 'token'],
        links: [{ label: '配大模型', hash: '#/settings?panel=api-ai' }, { label: '配 MinerU', hash: '#/settings?panel=api-mineru' }]
      },
      {
        q: '图表画廊、横向对比、深度分析在哪？',
        a: '都在左侧导航：图表画廊按图注跨文献找图（需要 PDF 已提取图片）；横向对比选 2–8 篇同主题文献，按模板把同样字段排成表；深度分析给单篇 22 个字段和五维评分，结果缓存在本地。',
        keywords: ['图表', '图', '对比', '横向', '深度', '分析', '画廊'],
        links: [{ label: '图表画廊', hash: '#/figures' }, { label: '横向对比', hash: '#/compare' }, { label: '深度分析', hash: '#/deep' }]
      },
      {
        q: '怎么导出 BibTeX 或 GB/T 7714 引用？',
        a: '打开文献详情页，引用面板里可以复制或导出 GB/T 7714、BibTeX 等格式。在装有 EndNote 的 Windows 本机，点「新建 EndNote 库」（需先退出 EndNote 桌面程序）会将题录和 PDF 一次入库并自动连接。向已有库添加题录时，使用「导出 EndNote 题录」，在 EndNote 中选择 EndNote Import 和 Discard Duplicates。整库导出在「设置 → 资产与备份 → 导出与备份」。',
        keywords: ['导出', 'bibtex', '引用', 'gbt', '文献格式', 'citation', 'endnote'],
        links: [{ label: '回文献库', hash: '#/' }, { label: '去导出与备份', hash: '#/settings?panel=assets-export' }]
      }
    ]
  },
  {
    name: '数据与备份',
    items: [
      {
        q: '数据存在哪？怎么备份、换电脑怎么迁？',
        a: '所有数据都在 data/ 目录（唯一的真源，不上云）。重要提醒：JSON 备份只含题录/笔记/总结/对话，不包含 PDF 原文与补充材料；完整迁移请先关闭程序，直接复制整个 data/ 文件夹到新电脑（API Key 经 Windows DPAPI 加密，换机后在设置重填即可）！日常轻量存档可到「设置 → 资产与备份 → 导出与备份」导出或导入 JSON 备份。',
        keywords: ['数据', '备份', '导出', '导入', '迁移', '换电脑', 'json', 'pdf', '原文', 'data'],
        links: [{ label: '去导出与备份', hash: '#/settings?panel=assets-export' }]
      },
      {
        q: '怎么在线更新版本？安装失败会丢数据吗？',
        a: '到「设置 → 关于 → 关于与更新」点「检查更新」，发现新版本后点「下载并准备安装」，校验 SHA-256 通过后点「立即安装」（桌面窗口会自动关闭升级并重开）。更新只替换程序文件，data/ 数据目录原样保留；若中途替换失败，安装助手会按日志自动回滚到旧版本。',
        keywords: ['更新', '升级', '新版本', '在线更新', '安装', '回滚', '失败', 'sha256', '关于'],
        links: [{ label: '检查更新', hash: '#/settings?panel=about' }]
      },
      {
        q: '关掉窗口或网页后，服务会一直占着端口吗？',
        a: '不会。双击 PaperLibrary.exe 打开的桌面窗口在关闭时会先保存数据，再停止后台服务并释放端口；命令行浏览器模式下，关掉所有页面 30 秒后也会自动保存退出。只有用 --idle-exit 0 启动过或需要立即强停时，才需运行 --stop。',
        keywords: ['端口', '关闭', '停止', '服务', '自动', '退出', '窗口'],
        links: [{ label: '看手册 3.9', hash: '#/guide' }]
      }
    ]
  },
  {
    name: '打不开 / 出问题',
    items: [
      {
        q: '缺少 WebView2 打不开桌面窗口怎么办？',
        a: '双击 PaperLibrary.exe 依赖 Microsoft Edge WebView2 Runtime（Win11 自带，Win10 装过新版 Edge 通常已有）。若系统缺失导致弹窗报错或打不开窗口，从微软官网下载安装「WebView2 常青版独立安装程序」（无需管理员权限）即可；也可在程序目录运行 runtime\\portable\\python.exe -m paperlib --port 4321 改用浏览器打开。',
        keywords: ['webview2', 'edge', '缺少', '窗口', '打不开', '启动器', 'exe', '运行时', '报错'],
        links: [{ label: '看手册 2.1', hash: '#/guide' }]
      },
      {
        q: '页面打不开、白屏或一直转圈怎么办？',
        a: '先双击 PaperLibrary.exe 确认桌面窗口与本地服务已启动（浏览器模式下地址为 http://127.0.0.1:4321/ ）。能打开但界面仍是旧的，按 Ctrl+Shift+R 强刷。仍不行请查看 data/logs/launcher.log 末尾报错。',
        keywords: ['打不开', '转圈', '白屏', '启动', '报错', '旧', '缓存'],
        links: [{ label: '看手册第 4 章', hash: '#/guide' }]
      },
      {
        q: '端口被占用 / 想换一个端口？',
        a: 'PaperLibrary.exe 固定使用 4321 端口。需要换端口时用命令行启动：便携包运行 runtime\\portable\\python.exe -m paperlib --port 4322 ，源码运行 python -m paperlib --port 4322 （浏览器访问 http://127.0.0.1:4322/ ）。若是旧浏览器实例未退干净，关掉所有页面等 30 秒自动退出，或加 --stop --port 4321 停止。',
        keywords: ['端口', '占用', '4321', '4322', '换端口', 'stop', '冲突'],
        links: [{ label: '看手册 2.3', hash: '#/guide' }]
      }
    ]
  }
]

/** 关键词包含匹配：每个词都要命中（问题 / 回答 / keywords 任一栏）。空查询返回空数组。 */
export function matchFaq (text) {
  const query = String(text || '').trim().toLowerCase()
  if (!query) return []
  const tokens = query.split(/\s+/).filter(Boolean)
  const out = []
  for (const group of FAQ_GROUPS) {
    for (const item of group.items) {
      const hay = (item.q + ' ' + item.a + ' ' + (item.keywords || []).join(' ')).toLowerCase()
      if (tokens.every(token => hay.includes(token))) out.push({ group: group.name, item })
    }
  }
  return out
}

export default { QUICK_START, FAQ_GROUPS, matchFaq }
