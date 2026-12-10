# 红帽社媒视频工作台

红帽 Torqlyncars 的 Windows 视频制作工具。上传一份需求表，确认首帧后开始制作，即可下载成片 MP4 和剪映草稿。红帽口播固定使用 ElevenLabs Skyler，成片全轨统一 1.20 倍速。

**[下载 Windows 64 位安装程序](https://github.com/jingrui87125-cpu/blue-hat-video-workbench/releases/download/red-v2026.12.10.1/RedHat-Workbench-Win64-Setup.exe)** · [红帽版本记录与 SHA-256](https://github.com/jingrui87125-cpu/blue-hat-video-workbench/releases/tag/red-v2026.12.10.1)

## 安装与第一次试跑

1. 双击安装程序。首次安装需要联网取得 Python 依赖和渲染组件。电脑已有兼容的 Shotcut 时，安装程序会复用它。
2. 从桌面打开「红帽视频工作台」。试跑可上传[示例需求表](workbench/examples/红帽离线首帧.csv)，在本期素材设置里上传[首镜示例图片](workbench/examples/红帽首帧试跑.webp)，关闭自动补图，再点生成首帧预览。
3. 正式制作前，从 Windows 开始菜单打开「配置红帽制作密钥」，输入有 Skyler 访问权限的 ElevenLabs API 密钥。如需云端出图或导演审片，分别填写 Toookens 或 OpenAI 密钥。每项密钥都保存在当前 Windows 用户的凭据管理器。
4. 核对车型、角色和文字后开始制作。制作数据默认保存在用户文档目录下的 `RedHatWorkbench`。

开发或自动化环境还可通过 `ELEVENLABS_API_KEY`、`TOOOKENS_API_KEY`、`DIRECTOR_OPENAI_API_KEY` 配置相应服务。

## 剪映工程

成片完成后下载剪映 `.jypack`，双击导入时间线。花字为原生文字轨，可改内容、字号、落位与入场时间。参数卡可整张移动或替换，逐词字幕、人物、口播和音效各自成轨。待审片的草稿 ZIP 可完整解压，再双击「一键安装并打开剪映.cmd」。

## 从源码启动或构建

使用 Python 3.12，在[红帽分支](https://github.com/jingrui87125-cpu/blue-hat-video-workbench/tree/red-hat-workbench)根目录执行：

```powershell
python -m pip install -r workbench/requirements.txt
python workbench/workbench.py --open
```

源码模式导出 MP4 需要 Shotcut 自带的 FFmpeg 和 MLT。也可在装有 .NET Framework 4.x x64 编译器的 Windows 上，从源码构建安装器：

```powershell
python packaging/build.py --out dist/RedHat-Workbench-Win64-Setup.exe
```

原创程序采用 [MIT 许可](LICENSE)。第三方软件、字体和剪映模板适用各自许可。
