import { addMessages } from "./i18n";

addMessages("zh-CN", { system: {
  ffmpegLocalDirectory: "本地目录", ffmpegChooseDirectory: "选择包含 FFmpeg 的目录", chooseDirectory: "选择目录", savePath: "保存路径", clearSelection: "清除选择", manualDownload: "手动下载", ffmpegSource: "FFmpeg 来源", ffmpegSourceHelp: "选择包含 ffmpeg 和 ffprobe 的目录；清除后自动检测受管版本、内置版本或系统 PATH。",
  whisperModelTitle: "Whisper 歌词识别模型", whisperModelHelp: "翻唱填词与歌词转录默认使用轻量 Small 模型；可在下方可选安装 Large V3 Turbo 或 Large V3 后在此切换。", whisperModelSelect: "当前识别模型", whisperModelSave: "保存模型", whisperModelSmall: "Whisper Small（默认轻量，~480 MB）", whisperModelTurbo: "Whisper Large V3 Turbo（高速高精度，~1.6 GB）", whisperModelLargeV3: "Whisper Large V3（最高精度，~3.1 GB）", whisperModelNotInstalled: "未安装",
  recovery: "设置恢复保护模式", recoveryTitle: "配置需要修复，原文件尚未被覆盖",
  recoveryDescription: "工具箱检测到设置文件无法安全读取，因此已停用所有设置写入。OAuth 凭据和账号映射不会被默认配置替换。",
  configFile: "配置文件", recoveryHelp: "请修复 JSON 与 schemaVersion，或从备份恢复此文件，然后重新启动@:{'brand.name'}。",
  terminateTitle: "终止这个实例？", terminateWarning: "未保存的工程修改会丢失。请确认已保存；其他实例会继续运行。", terminate: "终止实例", cancel: "取消",
  cleanup: "清理残留", deleteComponent: "删除组件", componentManagement: "本地组件管理", cleanupTitle: "清理“{name}”？", deleteTitle: "删除“{name}”？",
  componentRemoval: "此操作会删除@:{'brand.name'}管理的本地运行环境与对应配置。依赖此组件的工作流在重新安装前将不可用。",
  componentPreserved: "用户工程、输入素材以及已导出的输出文件不会被删除；之后仍可从组件中心重新安装。",
  modeChanged: "已切换到{mode}。", agentModeChanged: "Agent 已切换到 {mode} 模式。", agentEffortChanged: "Agent 强度已切换到 {level}。", updateFound: "发现新版本 v{version}。", latest: "当前已是最新稳定版。", newer: "当前应用版本高于最新稳定版。", scanComplete: "探测完成。",
  componentQueued: "组件已加入下载队列。", componentCancelled: "排队中的组件任务已取消。", componentRetried: "组件任务已重新加入队列。",
  startupFailed: "无法启动@:{'brand.name'}", startupHelp: "请通过桌面应用启动，而不是直接打开前端页面。", testConnection: "测试连接", deleteConnection: "删除连接"
} });

addMessages("en", { system: {
  ffmpegLocalDirectory: "Local directory", ffmpegChooseDirectory: "Choose a directory containing FFmpeg", chooseDirectory: "Choose directory", savePath: "Save path", clearSelection: "Clear selection", manualDownload: "Manual download", ffmpegSource: "FFmpeg source", ffmpegSourceHelp: "Choose a directory containing ffmpeg and ffprobe. Clearing it restores detection of managed, bundled, or system PATH versions.",
  whisperModelTitle: "Whisper lyrics recognition model", whisperModelHelp: "Cover and lyrics transcription defaults to lightweight Small; optionally install Large V3 Turbo or Large V3 below and switch here.", whisperModelSelect: "Active recognition model", whisperModelSave: "Save model", whisperModelSmall: "Whisper Small (default lightweight, ~480 MB)", whisperModelTurbo: "Whisper Large V3 Turbo (fast & accurate, ~1.6 GB)", whisperModelLargeV3: "Whisper Large V3 (highest accuracy, ~3.1 GB)", whisperModelNotInstalled: "not installed",
  recovery: "Settings recovery protection", recoveryTitle: "Settings need repair; the original file has been preserved",
  recoveryDescription: "The toolbox could not safely read its settings and has disabled settings writes. Default settings will not replace OAuth credentials or account mappings.",
  configFile: "Configuration file", recoveryHelp: "Repair the JSON and schemaVersion, or restore this file from a backup, then restart @:{'brand.name'}.",
  terminateTitle: "Terminate this instance?", terminateWarning: "Unsaved project changes will be lost. Save your work before continuing; other instances will keep running.", terminate: "Terminate instance", cancel: "Cancel",
  cleanup: "Clean up files", deleteComponent: "Delete component", componentManagement: "Local components", cleanupTitle: "Clean up “{name}”?", deleteTitle: "Delete “{name}”?",
  componentRemoval: "This removes the local runtime and configuration managed by @:{'brand.name'}. Workflows that depend on this component will be unavailable until it is reinstalled.",
  componentPreserved: "Your projects, input media, and exported files will be kept. You can reinstall the component from Components later.",
  modeChanged: "Switched to {mode}.", agentModeChanged: "Agent switched to {mode} mode.", agentEffortChanged: "Agent effort switched to {level}.", updateFound: "Version v{version} is available.", latest: "You are using the latest stable version.", newer: "Your app version is newer than the latest stable release.", scanComplete: "Scan complete.",
  componentQueued: "Component added to the download queue.", componentCancelled: "Queued component task cancelled.", componentRetried: "Component task queued again.",
  startupFailed: "Unable to start @:{'brand.name'}", startupHelp: "Start the desktop app instead of opening the frontend page directly.", testConnection: "Test connection", deleteConnection: "Delete connection"
} });
