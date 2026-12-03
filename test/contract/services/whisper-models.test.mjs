import assert from "node:assert/strict";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { stripTypeScriptTypes } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { compiled } from "../_lib/load.mjs";

const {
  createWhisperModelsController,
  hfCacheFolderName,
  whisperRepoForPlatform,
  whisperSpecById,
} = await compiled("services/whisper-models.js");
const { DesktopStateService } = await compiled("services/desktop-state.js");

const componentAudioSource = stripTypeScriptTypes(
  await readFile(new URL("../../../src/PiDesktop.Tauri/electron/services/component-audio-commands.ts", import.meta.url), "utf8"),
  { mode: "transform" },
);
const componentAudioModule = await import(`data:text/javascript,${encodeURIComponent(componentAudioSource)}`);

async function makeWorkspace() {
  const root = await mkdtemp(join(tmpdir(), "toneshuttle-whisper-"));
  const componentsDataRoot = join(root, "components-data");
  const creativeDataRoot = join(root, "creative-data");
  const componentsRoot = join(root, "components");
  await mkdir(join(componentsRoot, "pi-audio"), { recursive: true });
  await writeFile(join(componentsRoot, "pi-audio", "pi_audio.py"), "# stub\n", "utf8");
  return { root, componentsDataRoot, creativeDataRoot, componentsRoot };
}

test("optional Whisper Large V3 Turbo and Large V3 install, activate, switch, and remove safely", async () => {
  const { root, componentsDataRoot, creativeDataRoot, componentsRoot } = await makeWorkspace();
  try {
    let ensureCount = 0;
    const runnerCalls = [];
    const controller = createWhisperModelsController({
      componentsDataRoot,
      creativeDataRoot,
      componentsRoot,
      platform: "win32",
      arch: "x64",
      creativeRuntime: {
        ensure: async opts => {
          ensureCount += 1;
          opts?.onProgress?.(50, "Preparing Python 3.11");
          return "/managed/python.exe";
        },
      },
      runner: async (file, args, opts) => {
        runnerCalls.push({ file, args, env: opts.env });
        const modelIndex = args.indexOf("--model");
        const modelId = args[modelIndex + 1];
        const spec = whisperSpecById(modelId);
        const repo = whisperRepoForPlatform(spec, "win32", "x64");
        const snapshotPath = join(opts.env.HF_HUB_CACHE, hfCacheFolderName(repo), "snapshots", "rev1");
        await mkdir(snapshotPath, { recursive: true });
        await writeFile(join(snapshotPath, "config.json"), "{}", "utf8");
        await writeFile(join(snapshotPath, "model.bin"), "weights", "utf8");
        opts.onOutput?.("stderr", "Downloading model.bin 50%\n");
        return {
          stdout: JSON.stringify({
            tool: "pi-audio/download-whisper",
            model: modelId,
            backend: "faster-whisper",
            repo,
            snapshotPath,
          }),
          stderr: "",
          code: 0,
        };
      },
    });

    const initial = await controller.configuration();
    assert.equal(initial.activeModel, "small");
    assert.equal(initial.models.find(m => m.id === "large-v3-turbo")?.installed, false);
    assert.equal(initial.models.find(m => m.id === "large-v3")?.installed, false);
    await assert.rejects(() => controller.setActiveModel("large-v3"), /not installed yet/u);

    const progress = [];
    const turboResult = await controller.install("whisper-large-v3-turbo", {
      onProgress: (percent, detail) => progress.push({ percent, detail }),
    });
    assert.equal(ensureCount, 1);
    assert.equal(turboResult.modelId, "large-v3-turbo");
    assert.equal(turboResult.repo, "mobiuslabsgmbh/faster-whisper-large-v3-turbo");
    assert.equal(progress.at(-1).percent, 100);
    assert.ok(runnerCalls[0].args.includes("download-whisper"));
    assert.ok(runnerCalls[0].args.includes("large-v3-turbo"));
    assert.equal(await controller.activeModel(), "large-v3-turbo", "first optional install auto-activates from default small");

    const largeResult = await controller.install("whisper-large-v3");
    assert.equal(largeResult.modelId, "large-v3");
    assert.equal(largeResult.repo, "Systran/faster-whisper-large-v3");
    assert.equal(await controller.activeModel(), "large-v3-turbo", "installing a second model preserves existing optional choice");

    const switched = await controller.setActiveModel("large-v3");
    assert.equal(switched.succeeded, true);
    assert.equal(switched.activeModel, "large-v3");

    const freshReader = createWhisperModelsController({
      componentsDataRoot,
      creativeDataRoot,
      platform: "win32",
      arch: "x64",
    });
    const persisted = await freshReader.configuration();
    assert.equal(persisted.activeModel, "large-v3");
    assert.equal(persisted.models.find(m => m.id === "large-v3-turbo")?.installed, true);
    assert.equal(persisted.models.find(m => m.id === "large-v3")?.installed, true);
    assert.equal(persisted.models.find(m => m.id === "large-v3")?.active, true);

    const removed = await controller.remove("whisper-large-v3");
    assert.equal(removed.succeeded, true);
    const afterRemove = await controller.configuration();
    assert.equal(afterRemove.activeModel, "small", "removing the active optional model resets cleanly to small");
    assert.equal(afterRemove.models.find(m => m.id === "large-v3")?.installed, false);
    assert.equal(afterRemove.models.find(m => m.id === "large-v3-turbo")?.installed, true);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("Whisper installer rejects snapshot paths outside HF_HUB_CACHE and maps MLX repos on Apple Silicon", async () => {
  const { root, componentsDataRoot, creativeDataRoot, componentsRoot } = await makeWorkspace();
  try {
    assert.equal(whisperRepoForPlatform(whisperSpecById("large-v3"), "darwin", "arm64"), "mlx-community/whisper-large-v3-mlx");
    assert.equal(whisperRepoForPlatform(whisperSpecById("large-v3-turbo"), "darwin", "arm64"), "mlx-community/whisper-large-v3-turbo");

    const outsideSnapshot = join(root, "outside-snapshot");
    await mkdir(outsideSnapshot, { recursive: true });
    await writeFile(join(outsideSnapshot, "config.json"), "{}", "utf8");
    await writeFile(join(outsideSnapshot, "model.bin"), "weights", "utf8");

    const controller = createWhisperModelsController({
      componentsDataRoot,
      creativeDataRoot,
      componentsRoot,
      platform: "win32",
      arch: "x64",
      creativeRuntime: { ensure: async () => "/managed/python.exe" },
      runner: async () => ({
        stdout: JSON.stringify({
          tool: "pi-audio/download-whisper",
          model: "large-v3",
          backend: "faster-whisper",
          repo: "Systran/faster-whisper-large-v3",
          snapshotPath: outsideSnapshot,
        }),
        stderr: "",
        code: 0,
      }),
    });
    await assert.rejects(() => controller.install("whisper-large-v3"), /escapes its managed directory/u);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("component-audio-commands wires optional Whisper queue install, cancel/retry, switch, and remove", async () => {
  const { root, componentsDataRoot, creativeDataRoot, componentsRoot } = await makeWorkspace();
  try {
    let finishDownload;
    const controller = createWhisperModelsController({
      componentsDataRoot,
      creativeDataRoot,
      componentsRoot,
      platform: "win32",
      arch: "x64",
      creativeRuntime: { ensure: async () => "/managed/python.exe" },
      runner: async (_file, args, opts) => new Promise((resolveRun, rejectRun) => {
        const modelId = args[args.indexOf("--model") + 1];
        const repo = whisperRepoForPlatform(whisperSpecById(modelId), "win32", "x64");
        const onAbort = () => rejectRun(Object.assign(new Error("aborted"), { name: "AbortError" }));
        if (opts.signal?.aborted) { onAbort(); return; }
        opts.signal?.addEventListener("abort", onAbort, { once: true });
        finishDownload = async () => {
          opts.signal?.removeEventListener("abort", onAbort);
          const snapshotPath = join(opts.env.HF_HUB_CACHE, hfCacheFolderName(repo), "snapshots", "rev1");
          await mkdir(snapshotPath, { recursive: true });
          await writeFile(join(snapshotPath, "config.json"), "{}", "utf8");
          await writeFile(join(snapshotPath, "model.bin"), "weights", "utf8");
          resolveRun({
            stdout: JSON.stringify({ tool: "pi-audio/download-whisper", model: modelId, backend: "faster-whisper", repo, snapshotPath }),
            stderr: "",
            code: 0,
          });
        };
      }),
    });

    const handlers = new Map();
    componentAudioModule.registerComponentAudioCommands(
      { register: (name, handler) => handlers.set(name, handler) },
      { dataRoot: componentsDataRoot, whisperModels: controller },
    );

    const waitFor = async (predicate, message) => {
      const deadline = Date.now() + 5000;
      while (!predicate() && Date.now() < deadline) await new Promise(resolve => setTimeout(resolve, 10));
      assert.ok(predicate(), message);
    };

    const list = await handlers.get("queue_component_install")({ id: "whisper-large-v3-turbo" });
    const task = list[0];
    assert.equal(task.displayName, "Whisper Large V3 Turbo");
    await waitFor(() => typeof finishDownload === "function", "download runner should start");
    await handlers.get("cancel_component_install")({ taskId: task.id });
    assert.equal(task.status, "cancelled");

    finishDownload = undefined;
    await handlers.get("retry_component_install")({ taskId: task.id });
    await waitFor(() => typeof finishDownload === "function", "retry should restart download");
    await finishDownload();
    await waitFor(() => task.status === "completed", "retried Whisper install should complete");
    assert.equal(task.whisperModel, "large-v3-turbo");

    const cfg = await handlers.get("get_whisper_configuration")({});
    assert.equal(cfg.activeModel, "large-v3-turbo");
    const setSmall = await handlers.get("set_whisper_model")({ model: "small" });
    assert.equal(setSmall.succeeded, true);
    assert.equal((await handlers.get("get_whisper_configuration")({})).activeModel, "small");

    await assert.rejects(() => handlers.get("remove_local_component")({ id: "pi-audio" }), /Bundled components cannot be removed/u);
    const removed = await handlers.get("remove_local_component")({ id: "whisper-large-v3-turbo" });
    assert.equal(removed.succeeded, true);
    assert.equal((await handlers.get("get_whisper_configuration")({})).models.find(m => m.id === "large-v3-turbo")?.installed, false);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("DesktopStateService exposes optional Whisper components even when SynthV integration is off", async () => {
  const directory = await mkdtemp(join(tmpdir(), "toneshuttle-whisper-state-"));
  try {
    const runtime = { settingsSnapshot: () => ({ pluginInternalFunctionsEnabled: false, pluginAdvancedFunctionsEnabled: false }) };
    const ai = { ai_provider_state: async () => ({ providers: [] }), agent_budgets: async () => ({}) };
    const probe = {
      scanInstallations: async () => [],
      profileState: async () => ({ supported: true, slots: [], concurrentProvider: { available: false, detail: "none" } }),
      bridgeStatus: async () => ({ connected: false }),
      getAutostart: async () => ({ enabled: false, error: null }),
    };
    const state = new DesktopStateService(directory, "0.2.0", runtime, ai, probe);
    await state.load();
    await state.setIntegration("synthv", "off");
    const app = await state.bootstrap();
    assert.equal(app.whisperModel, "small");
    assert.ok(app.components.some(c => c.id === "whisper-large-v3-turbo" && c.installable === true));
    assert.ok(app.components.some(c => c.id === "whisper-large-v3" && c.installable === true));
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});
