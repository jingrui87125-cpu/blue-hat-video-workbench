# 蓝帽社媒视频工作台

Windows 本地视频制作工具。设计师选择蓝帽 RevLMP 预设，上传一份需求表，确认首帧后开始制作。随包提供本期蓝帽人物、动作和四张参考卡，分别对应原厂功率、后驱、六速手动和双座布局。

**[下载 Windows 64 位安装程序](https://github.com/jingrui87125-cpu/blue-hat-video-workbench/releases/latest/download/BlueHat-Workbench-Win64-Setup.exe)** · [版本记录与 SHA-256](https://github.com/jingrui87125-cpu/blue-hat-video-workbench/releases/latest)

## 安装与第一次试跑

1. 双击安装程序。首次安装需要联网下载 Python 依赖与英语配音模型。电脑已有兼容的 Shotcut 时会复用，否则安装程序会下载渲染组件。软件下载后会逐项校验。
2. 从桌面打开「蓝帽视频工作台」。在本机浏览器中选择「蓝帽 · RevLMP」，上传一份需求表。
3. 第一次可下载并解压[首帧试跑素材包](https://github.com/jingrui87125-cpu/blue-hat-video-workbench/releases/latest/download/BlueHat-First-Preview.zip)。上传[示例需求表](workbench/examples/蓝帽离线首帧.csv)，在本期素材设置中选择[原厂功率图片](workbench/examples/原厂额定功率.webp)作为首镜主画面，关闭自动补图并生成首帧预览。这一步可以离线完成。
4. 使用自己的资料时，可上传车型图片、英文口播或人物动作。核对首帧的车型、角色和文字后开始制作。完成后，从项目中取回 MP4 或剪映草稿。

云端出图、即梦动作、导演审片按所选服务的账户和套餐运行。Windows 开始菜单中的「配置蓝帽制作密钥」可保存本机用户的 Toookens 和导演凭据。制作数据默认保存在用户文档下的 `BlueHatWorkbench`。

## 剪映与第 14 期

第 14 期示例提供 20 个分镜、45 段声音的时码和 8 条剪映轨道的编辑数据。持有原始媒体时可以重建这期的音效精调工程。编辑方法和输入清单见[第 14 期示例](examples/blue14/README.md)。

工作台导出的剪映 ZIP 可以转换成带素材的 `.jypack`。在源码目录中运行 `python workbench/blue14_portable.py 输入.zip 输出.jypack`。

## 从源码启动或构建

使用 Python 3.12。在仓库根目录执行：

```powershell
python -m pip install -r workbench/requirements.txt
python workbench/workbench.py --open
```

源码模式下，MP4 导出使用 Shotcut 的 FFmpeg 和 MLT。Windows 安装器会配置这些运行组件。要从源码构建同名安装器，在装有 .NET Framework 4.x x64 编译器的 Windows 上运行：

```powershell
python packaging/build.py --out dist/BlueHat-Workbench-Win64-Setup.exe
```

本公开版基于 Windows 工作台 2026.12.08.4。原创程序采用 [MIT 许可](LICENSE)。第三方软件、字体和剪映模板遵循各自许可；账号角色、品牌和参考素材的使用范围见[素材说明](workbench/素材说明.txt)。

