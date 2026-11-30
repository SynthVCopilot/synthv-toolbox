# SynthV 片段 A/B 捕获

## 目标

片段 A/B 检查用于替代调声迭代中的重复完整渲染。用户选择短时间范围后，Toneshuttle（声梭）自动定位、播放、停止并恢复 SynthV 播放头，同时捕获该次播放的音频。基线 A 可以保留不动；每次修改后只捕获候选 B，再做快速对齐比较。

这条路径不会启动 `pi-audio`、PANNs 或模型推理。它只执行短时本机捕获、单声道 WAV 裁切和确定性指标计算，因此适合作为连续片段优化与 Copilot 复检的默认方式。

## 实现边界

- 捕获只录所选 SynthV standalone 进程（Windows 含其子进程）的输出，不录系统混音，也不捕获 DAW 中的 SynthV 插件：
  - Windows 使用 WASAPI 进程回环，需要 Windows 10 build 20348 或更高版本；不会弹出权限请求。
  - macOS 使用 Core Audio Process Tap，需要 macOS 14.2 或更高版本；首次捕获时系统会请求“系统音频录制”权限，权限记在 Toneshuttle 应用名下。
  - 其他平台、版本过低或安装包缺少捕获组件时，capability 返回明确的不可用原因；A/B WAV 比较本身跨平台可用。
- 捕获由安装包内的独立可执行文件 `components/audio-capture/bin/audio-capture(.exe)` 完成，主程序通过标准输入输出控制它：启动参数为 `--pid <PID> --output <新 WAV 路径>`；它在标准输出逐行写 JSON 事件（`ready` 表示已开始收帧，之后是 `finished`（含采样率、声道、帧数、数据中断次数）或 `error`（含阶段、错误码、说明））；标准输入收到一行或被关闭即停止并写完 WAV。
- 播放控制经已连接的 SynthV Bridge（`sv_ui` 的 `playback` 动作）完成。Bridge 只连接一个 SynthV 实例且不报告其 PID：多个实例并存时必须选择 PID，并确保 Bridge 运行在同一实例中；若该 PID 在播放期间没有任何声音，本次捕获会被拒绝。
- 单次目标片段最长 30 秒，前后保护区各最多 2 秒。捕获开始前 SynthV 必须处于 stopped 状态，避免中断用户正在进行的试听。
- 输出写入应用数据目录的 `creative/ab-captures/`。最终片段是单声道 PCM16 WAV（Windows 为 48 kHz，macOS 为 tap 的原生采样率），并带有 JSON 元数据、SHA-256、边界不确定度与快速电平指标；捕获与比较结果记入创作历史。

## 捕获时序

1. 枚举并确认 SynthV standalone PID；多个实例并存时必须明确选择。
2. 读取已连接宿主的 Session（若有）、播放状态和原播放头。正在播放时直接拒绝操作。
3. 将播放头移到 `起点 - 前置保护区`，先启动进程回环并等待捕获器就绪，再让 Bridge 播放。
4. 轮询实际播放状态，达到 `终点 + 后置保护区` 后停止播放和捕获。
5. 恢复原播放头，检查捕获中断和宿主 Session（若有）是否变化。
6. 根据播放命令往返时间估计真实起播边界，裁出用户请求的精确范围，原始保护区文件随即删除。

任何捕获数据中断、提前停止、超时、进程消失、Session 切换或整段无声都会让本次结果失败，避免用不可信的片段产生 A/B 结论。

## 快速比较

比较器接受 PCM16 或 IEEE float32 RIFF/WAVE，先下混为单声道，再在用户给定范围内搜索回环延迟。对齐后输出：

- 波形相关性、差分 RMS 和综合相似度；
- 响度、峰值、削波比例和高频变化；
- 自动对齐偏移、有效重叠时长和变化分级。

比较只返回结构化指标和本地文件路径，默认不把音频字节嵌入 Copilot 消息，也不上传音频。

## MCP 暴露与音频模态听审（可选）

为了配合具备原生音频理解能力的外部 MCP 宿主，以上能力同时经由本地 HTTP MCP 的 `toolbox_internal`（`capability: "creative"`）暴露：

- `audio_capture_capability`、`list_synthv_capture_targets`、`capture_synthv_clip`、`compare_synthv_clips`；
- `slice_audio_clip`：对显式提供的本地绝对路径音频做有界（≤ 30 秒）安全切片，`.wav` 走纯 TypeScript 裁切，常见非 WAV 格式经受管 FFmpeg 转为单声道 PCM16 WAV 后写入 `creative/audio-slices/`，绝不覆盖原文件。
- **默认纯文本兼容**：不传额外标志时，所有工具仍仅返回结构化 JSON 指标与本地文件路径。
- **显式内联音频开关**：仅当调用方对 `capture_synthv_clip` 或 `slice_audio_clip` 显式传入 `includeInlineAudio: true` 时，才限制时长 ≤ 20 秒、默认下采样至 `16000` Hz（或 `previewSampleRate` 指定的 `16000`/`24000`）单声道预览 WAV，并校验文件位于受管输出目录且体积 ≤ 1 MiB 后，在 MCP 响应中附加标准 `type: "audio"` 内容块；原始全采样率 `outputPath` 仍保留用于 `compare_synthv_clips`。当「设置 > 集成」关闭 SynthV 时，`capture_synthv_clip` 与 `list_synthv_capture_targets` 被拒绝，而纯本地 `slice_audio_clip`、`compare_synthv_clips` 与 `audio_capture_capability` 保持可用。

## 使用方式

在“工具箱 → 片段 A/B 检查”中：

1. 在 SynthV 中运行 Bridge 脚本完成连接，并让 SynthV 停止播放。
2. 选择 standalone 实例，填写起点和终点，捕获 A 基线。
3. 在 SynthV 中修改目标片段，捕获 B 候选。
4. 运行“对齐并比较 A/B”。后续迭代可以继续保留 A，只替换 B。

## 验证

合同测试覆盖 WAV 解析与写出、指标、裁切、已知延迟恢复、能力门控、参数上限与进程识别，并以性质测试检查：自比较恒为零偏移的完全一致、对齐偏移不越界、限带信号的延迟被精确找回。流程测试经命令注册表驱动真实内嵌 Bridge、假 SynthV 宿主与遵循同一标准输入输出协议的假捕获程序，覆盖捕获、恢复播放头、元数据、A/B 分级与各类拒绝路径。Windows 与 macOS 构建会用 CMake 编译捕获可执行文件。真实设备联调仍需要在对应系统上运行 Synthesizer V Studio standalone。
