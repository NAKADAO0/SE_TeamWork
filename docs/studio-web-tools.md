# Studio 网页制作与验收

在启动 Studio 的 Python 环境中安装项目依赖和 Playwright，确保本机可用 Chromium。若浏览器位于非标准路径，将 STUDIO_BROWSER 指向浏览器程序。新功能需要运行更新后的服务。

## 从哪里开始

- 新建项目时勾选「联网搜索」可从输入和需求阶段开始检索。项目规则中的搜索面板能调整自动或强制模式并查看结果。旧项目默认关闭。
- 明确提出 Three.js、WebGL 或三维建模需求可自动匹配 threejs-web 模板。也可在模板选择器中指定「Three.js 三维 Web 应用」。
- 普通 FastAPI 应用可勾选「视觉验收」。三维模板始终验证。只有首页适合直接打开且提供实际可见内容的项目才应开启。登录后的页面和业务路径仍由单独的浏览器用例负责。
- 产品圆桌的设计 QA 自动使用仓库中的 [frontend-design](../backend/studio/skills/frontend-design/SOURCE.md)。它检查首屏、内容层级、字体、配色、移动操作和错误恢复。交互与产品角色回应，已采纳的意见进入 ui_acceptance。设计讨论不会声称已经运行程序。

可用以下需求创建三维项目。

> 用 Three.js 制作网页建模工作台。打开首页展示可旋转的立体网格，在桌面和手机上都能缩放视角。允许添加立方体、拖动坐标轴修改位置和导出 GLB。使用本地依赖。

## 检索范围与成本

通过 POST /studio/runs 新建项目时可加入以下字段。

```json
{
  "source": "使用 Three.js 制作网页建模工作台",
  "roundtable": true,
  "coordinated": true,
  "web_search": {"enabled": true, "mode": "auto", "max_keyword": 2, "limit": 2},
  "visual_review": true
}
```

- 参数 mode 需要明确指定。auto 匹配到主题才检索，force 在未命中时也会选择预设公共主题。max_keyword 和 limit 在 1 至 3 之间，分别限制单次选择的主题数和每类阶段记录的不同主题数。每次注入最多五条参考资料。
- 服务端可配置 BRAVE_SEARCH_API_KEY 以使用 [Brave Web Search](https://api-dashboard.search.brave.com/api-reference/web/search/get)。没有密钥时，按主题查询 MDN、npm 或 Stack Overflow。后者是技术资料检索，覆盖范围有限。
- 只有 [公共主题目录](../backend/studio/research.py) 中的词和预设的阶段用途能用于检索。搜索服务不会收到用户需求原文、源码、密钥、路径和报错堆栈。查询仍会向资料提供方透露公开主题。不会自动访问结果指向的网站或运行其中的命令。STUDIO_SEARCH_OFF=1 可关闭运行中的检索。
- 每个运行独立保存记录。同一运行不重复查询已有的公共资料。GET /studio/runs/{rid}/research 返回阶段、主题、来源和状态；不可用时继续原工作流，不把查询失败当成通过验收。

## 依赖与视觉证据

Three.js 0.170.0 的模块、控制器、GLTF 导入导出模块、工具和许可证有固定来源及 SHA-256 清单。首次使用从 jsDelivr 获取，写入 Studio 执行目录下的 browser-cache。后续使用时重新校验。STUDIO_ASSETS_OFFLINE=1 仅允许已缓存的依赖，缺失或损坏会明确报错。此开关与资料检索分开。

Studio 在工程基座中安装 static/vendor/three/，并写入 studio-lock.json。不要把该目录列为模型生成目标。更改版本需先核实上游文件、更新 [依赖清单](../backend/studio/web_assets.py) 并复测。运行时不执行包管理器安装脚本。

通过原有基础检查和冒烟后，视觉检查使用临时数据库及回环 HTTP 服务，检验 1366×850 和 390×844 两种尺寸。报告记录页面错误、横向溢出、图片加载、控件尺寸和标签情况。控件数量与标签为提示性指标。三维项目还要加载锁定的模块、提交 WebGL2 绘制、显示非纯色画布并在拖动后产生可测变化。这是画面变化检测，不能单独证明模型的几何精度。截图位于运行证据库，可从测试报告查看。证据绑定提交和验收摘要。

## 复现验证

在项目根目录执行以下命令。

```sh
python -m pytest -q tests/test_studio_web_tools.py
python -m tools.verify_three_web
```

第二条命令会新建临时工作区并下载已锁定的依赖。使用固定模型响应和 [三维示例](../examples/threejs-web/index.html) 运行真实执行图。它验证 Git、pytest、HTTP、浏览器绘制、拖动、归档，以及添加立方体后导出 GLB 再读入两个网格。它不调用真实生成模型，也不使用现有项目的执行记录。
