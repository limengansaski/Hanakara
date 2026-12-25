# Hanakara Android 云端自动打包与安装指南（零代码操作）

你不需要在自己电脑上安装 Android Studio 或配置任何编程环境，直接用 GitHub 免费云端编译即可拿到手机安装包（APK）。

## 一、如何获得 APK 安装包

1. 打开你的 GitHub 仓库（`limengansaski/Hanakara`），建议新建一个分支（例如 `android`），把本次压缩包里的 `core/`、`android/`、`.github/workflows/android-build.yml`、`docs/` 覆盖上传上去。
2. 上传完成后，点击仓库顶部的 **Actions** 标签页。
3. 在左侧找到 **Build Hanakara Android APK**，如果未自动开始，点击右侧 **Run workflow** 按钮手动触发。
4. 等待约 3–6 分钟变绿后，点进这次运行记录，拉到底部 **Artifacts** 区域，点击下载 **Hanakara-Android-Phase1-debug-apk**（解压后就是 `.apk` 文件）。

## 二、手机 / 平板安装与测试清单（Phase 1）

把 `.apk` 传到你的三台测试设备（小米 17 Pro、红米 K Pad、红米 Turbo 4 Pro）直接安装即可，**不需要 Root 权限**：

1. **工程管理**：点右下角 `+` 新建一首歌，确认列表能保存、重新打开和删除。
2. **① 歌词页**：搜一首日语歌（支持网易云 / QQ / 酷狗 / LRCLIB），点击一条结果导入原文与译文，测试译文繁简转换与保存。
3. **② 注音页**：点击「离线词表注音」，检查振假名实时预览区是否正常把假名排在汉字上方；如填入 OpenAI 兼容 API Key，也可测试「AI 在线注音」。
4. **平板自适应检查**：在红米 K Pad 横屏打开，确认左侧自动切换为侧边导航栏，歌词与注音页自动变成左右分栏。
5. **硬件信息确认**：点开「设置」页，查看底部「本机硬件探测」显示的芯片平台名称（后续 Phase 5 接 NPU 时需要用到）。
