import { spawn, type ChildProcess } from "node:child_process";
import { randomUUID } from "node:crypto";
import { lstat, mkdir, readdir, readFile, realpath, rename, rm, writeFile } from "node:fs/promises";
import { dirname, isAbsolute, join, relative, resolve, sep } from "node:path";

export const WHISPER_MODEL_IDS = ["small", "large-v3-turbo", "large-v3"] as const;
export type WhisperModelId = (typeof WHISPER_MODEL_IDS)[number];

export const OPTIONAL_WHISPER_COMPONENT_IDS = ["whisper-large-v3-turbo", "whisper-large-v3"] as const;
export type OptionalWhisperComponentId = (typeof OPTIONAL_WHISPER_COMPONENT_IDS)[number];

export interface WhisperModelSpec {
  id: WhisperModelId;
  componentId?: OptionalWhisperComponentId;
  displayName: string;
  description: string;
  approxSize: string;
  fasterWhisperRepo: string;
  mlxRepo: string;
}

export interface WhisperModelStatus {
  id: WhisperModelId;
  componentId?: OptionalWhisperComponentId;
  displayName: string;
  description: string;
  approxSize: string;
  repo: string;
  optional: boolean;
  installed: boolean;
  removable: boolean;
  active: boolean;
  status: string;
}

export interface WhisperConfiguration {
  activeModel: WhisperModelId;
  models: WhisperModelStatus[];
}

export interface WhisperModelInstallOptions {
  signal?: AbortSignal;
  onProgress?: (progress: number, detail: string) => void;
}

export interface WhisperModelInstallResult {
  modelId: WhisperModelId;
  backend: string;
  repo: string;
  snapshotPath: string;
  pythonPath: string;
}

export interface WhisperModelsController {
  isOptionalComponentId(id: string): id is OptionalWhisperComponentId;
  displayName(componentId: string): string;
  configuration(): Promise<WhisperConfiguration>;
  activeModel(): Promise<WhisperModelId>;
  setActiveModel(model: WhisperModelId): Promise<{ succeeded: boolean; summary: string; detail: string; activeModel: WhisperModelId }>;
  install(componentId: OptionalWhisperComponentId, options?: WhisperModelInstallOptions): Promise<WhisperModelInstallResult>;
  remove(componentId: OptionalWhisperComponentId): Promise<{ succeeded: boolean; summary: string; detail: string }>;
}

export interface WhisperProcessOptions {
  env: NodeJS.ProcessEnv;
  signal?: AbortSignal;
  timeoutMs?: number;
  onOutput?: (stream: "stdout" | "stderr", chunk: string) => void;
}

export type WhisperProcessRunner = (
  file: string,
  args: string[],
  options: WhisperProcessOptions,
) => Promise<{ stdout: string; stderr: string; code: number }>;

export interface WhisperModelsOptions {
  componentsDataRoot: string;
  creativeDataRoot: string;
  componentsRoot?: string;
  creativeRuntime?: {
    ensure(options?: { signal?: AbortSignal; onProgress?: (progress: number, detail: string) => void }): Promise<string>;
  };
  platform?: NodeJS.Platform;
  arch?: string;
  runner?: WhisperProcessRunner;
}

interface WhisperConfigFile {
  model?: string;
}

interface WhisperMarkerFile {
  schemaVersion: 1;
  managed: true;
  modelId: WhisperModelId;
  backend: string;
  repo: string;
  snapshotPath: string;
  installedAtUtc: string;
}

const MAX_JSON_BYTES = 64 * 1024;
const MAX_OUTPUT_BYTES = 256 * 1024;
const DOWNLOAD_TIMEOUT_MS = 60 * 60_000;

export const WHISPER_MODEL_CATALOG: readonly WhisperModelSpec[] = [
  {
    id: "small",
    displayName: "Whisper Small",
    description: "Default lightweight lyrics transcription model (~480 MB, downloaded on demand).",
    approxSize: "~480 MB",
    fasterWhisperRepo: "Systran/faster-whisper-small",
    mlxRepo: "mlx-community/whisper-small-mlx",
  },
  {
    id: "large-v3-turbo",
    componentId: "whisper-large-v3-turbo",
    displayName: "Whisper Large V3 Turbo",
    description: "Optional fast, high-accuracy Whisper V3 Turbo model for lyrics transcription and cover workflows (~1.6 GB).",
    approxSize: "~1.6 GB",
    fasterWhisperRepo: "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
    mlxRepo: "mlx-community/whisper-large-v3-turbo",
  },
  {
    id: "large-v3",
    componentId: "whisper-large-v3",
    displayName: "Whisper Large V3",
    description: "Optional maximum-accuracy Whisper Large V3 model for complex vocals and multilingual lyrics (~3.1 GB).",
    approxSize: "~3.1 GB",
    fasterWhisperRepo: "Systran/faster-whisper-large-v3",
    mlxRepo: "mlx-community/whisper-large-v3-mlx",
  },
];

export function isWhisperModelId(value: unknown): value is WhisperModelId {
  return typeof value === "string" && (WHISPER_MODEL_IDS as readonly string[]).includes(value);
}

export function isOptionalWhisperComponentId(value: unknown): value is OptionalWhisperComponentId {
  return typeof value === "string" && (OPTIONAL_WHISPER_COMPONENT_IDS as readonly string[]).includes(value);
}

export function whisperSpecById(id: WhisperModelId): WhisperModelSpec {
  const found = WHISPER_MODEL_CATALOG.find(item => item.id === id);
  if (!found) throw new Error(`Unsupported Whisper model: ${id}`);
  return found;
}

export function whisperSpecByComponentId(componentId: OptionalWhisperComponentId): WhisperModelSpec {
  const found = WHISPER_MODEL_CATALOG.find(item => item.componentId === componentId);
  if (!found) throw new Error(`Unsupported Whisper component: ${componentId}`);
  return found;
}

export function whisperRepoForPlatform(spec: WhisperModelSpec, platform: NodeJS.Platform = process.platform, arch: string = process.arch): string {
  return isMlxPlatform(platform, arch) ? spec.mlxRepo : spec.fasterWhisperRepo;
}

export function hfCacheFolderName(repo: string): string {
  return `models--${repo.replaceAll("/", "--")}`;
}

export async function readConfiguredWhisperModel(componentsDataRoot: string): Promise<WhisperModelId> {
  const configPath = join(resolve(componentsDataRoot), "whisper.json");
  try {
    const info = await lstat(configPath);
    if (!info.isFile() || info.isSymbolicLink() || info.size > MAX_JSON_BYTES) return "small";
    const parsed = JSON.parse(await readFile(configPath, "utf8")) as WhisperConfigFile;
    return isWhisperModelId(parsed?.model) ? parsed.model : "small";
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return "small";
    return "small";
  }
}

export async function writeConfiguredWhisperModel(componentsDataRoot: string, model: WhisperModelId): Promise<void> {
  const configPath = join(resolve(componentsDataRoot), "whisper.json");
  await writeJsonAtomic(configPath, { model });
}

export function createWhisperModelsController(options: WhisperModelsOptions): WhisperModelsController {
  const componentsDataRoot = resolve(options.componentsDataRoot);
  const creativeDataRoot = resolve(options.creativeDataRoot);
  const componentsRoot = options.componentsRoot ? resolve(options.componentsRoot) : undefined;
  const platform = options.platform ?? process.platform;
  const arch = options.arch ?? process.arch;
  const runner = options.runner ?? runProcess;
  const hfRoot = join(creativeDataRoot, "models", "huggingface");
  const hfHubCache = join(hfRoot, "hub");
  const markerRoot = join(creativeDataRoot, "models", "whisper");

  const isInstalled = async (spec: WhisperModelSpec): Promise<boolean> => {
    const repo = whisperRepoForPlatform(spec, platform, arch);
    const markerPath = join(markerRoot, `${spec.id}.json`);
    if (await hasValidMarker(markerPath, hfHubCache, spec.id, repo)) return true;
    return hasValidHfSnapshot(hfHubCache, repo);
  };

  const configuration = async (): Promise<WhisperConfiguration> => {
    const configured = await readConfiguredWhisperModel(componentsDataRoot);
    const installedEntries = await Promise.all(WHISPER_MODEL_CATALOG.map(async spec => ({ spec, installed: await isInstalled(spec) })));
    const configuredEntry = installedEntries.find(item => item.spec.id === configured);
    const activeModel: WhisperModelId = configured === "small" || configuredEntry?.installed ? configured : "small";
    const models: WhisperModelStatus[] = installedEntries.map(({ spec, installed }) => {
      const repo = whisperRepoForPlatform(spec, platform, arch);
      const optional = spec.componentId !== undefined;
      const active = activeModel === spec.id;
      const status = !optional
        ? active ? "Active default model (downloaded on first transcription if not yet cached)." : "Available default lightweight model."
        : installed
          ? active ? `Installed and active (${spec.approxSize}).` : `Installed (${spec.approxSize}); select in Whisper settings to activate.`
          : `Optional model (${spec.approxSize}); click to download into local cache.`;
      return {
        id: spec.id,
        ...(spec.componentId ? { componentId: spec.componentId } : {}),
        displayName: spec.displayName,
        description: spec.description,
        approxSize: spec.approxSize,
        repo,
        optional,
        installed,
        removable: optional && installed,
        active,
        status,
      };
    });
    return { activeModel, models };
  };

  const activeModel = async (): Promise<WhisperModelId> => (await configuration()).activeModel;

  const setActiveModel = async (model: WhisperModelId) => {
    if (!isWhisperModelId(model)) throw new Error(`Unsupported Whisper model: ${String(model)}`);
    const spec = whisperSpecById(model);
    if (spec.componentId) {
      const installed = await isInstalled(spec);
      if (!installed) {
        throw new Error(`${spec.displayName} is not installed yet. Install it from the Components page first.`);
      }
    }
    await writeConfiguredWhisperModel(componentsDataRoot, model);
    return {
      succeeded: true,
      summary: `Whisper model set to ${spec.displayName}.`,
      detail: `${spec.id} (${whisperRepoForPlatform(spec, platform, arch)})`,
      activeModel: model,
    };
  };

  const install = async (componentId: OptionalWhisperComponentId, installOptions: WhisperModelInstallOptions = {}): Promise<WhisperModelInstallResult> => {
    throwIfAborted(installOptions.signal);
    const spec = whisperSpecByComponentId(componentId);
    if (!options.creativeRuntime) throw new Error("The local creative Python runtime is not configured.");
    if (!componentsRoot) throw new Error("The components directory is not configured.");
    const piAudioScript = join(componentsRoot, "pi-audio", "pi_audio.py");
    await assertRegularFile(piAudioScript, "The pi-audio component script is missing or unsafe.");

    progress(installOptions.onProgress, 2, `Preparing local Python runtime for ${spec.displayName}`);
    const pythonPath = await options.creativeRuntime.ensure({
      signal: installOptions.signal,
      onProgress: (runtimePercent, detail) => {
        const mapped = Math.min(35, Math.max(2, Math.round(2 + runtimePercent * 0.33)));
        progress(installOptions.onProgress, mapped, detail || `Preparing local Python runtime for ${spec.displayName}`);
      },
    });
    throwIfAborted(installOptions.signal);
    if (typeof pythonPath !== "string" || !pythonPath.trim()) {
      throw new Error("The creative runtime did not return a Python executable path.");
    }

    await mkdir(hfHubCache, { recursive: true, mode: 0o700 });
    await mkdir(markerRoot, { recursive: true, mode: 0o700 });
    const repo = whisperRepoForPlatform(spec, platform, arch);
    progress(installOptions.onProgress, 38, `Downloading ${spec.displayName} (${spec.approxSize}) from ${repo}`);

    let downloadProgress = 38;
    const env: NodeJS.ProcessEnv = {
      ...process.env,
      PYTHONDONTWRITEBYTECODE: "1",
      SYNTHV_TOOLBOX_DATA_ROOT: creativeDataRoot,
      HF_HOME: hfRoot,
      HF_HUB_CACHE: hfHubCache,
    };
    const result = await runner(pythonPath, [piAudioScript, "download-whisper", "--model", spec.id], {
      env,
      signal: installOptions.signal,
      timeoutMs: DOWNLOAD_TIMEOUT_MS,
      onOutput: (_stream, chunk) => {
        const lines = chunk.split(/\r?\n/u).map(line => line.trim()).filter(Boolean);
        for (const line of lines) {
          if (/fetching|downloading|model\.bin|safetensors|tokenizer|config\.json|%/iu.test(line)) {
            downloadProgress = Math.min(94, downloadProgress + 1);
            progress(installOptions.onProgress, downloadProgress, line.slice(0, 160));
          }
        }
      },
    });
    throwIfAborted(installOptions.signal);
    if (result.code !== 0) {
      const parsedError = tryParseJsonError(result.stdout);
      const detail = parsedError || (result.stderr || result.stdout).trim().slice(-2000);
      throw new Error(`Downloading ${spec.displayName} failed${detail ? `: ${detail}` : ` (exit code ${result.code})`}`);
    }

    const payload = parseDownloadPayload(result.stdout);
    if (payload.model !== spec.id || payload.repo !== repo) {
      throw new Error(`Downloaded Whisper model metadata mismatch (expected ${spec.id} / ${repo}).`);
    }
    const canonicalHub = await realpath(hfHubCache);
    const snapshotInfo = await lstat(payload.snapshotPath);
    if (!snapshotInfo.isDirectory() || snapshotInfo.isSymbolicLink()) {
      throw new Error("Downloaded Whisper snapshot path must be a real directory.");
    }
    const canonicalSnapshot = await realpath(payload.snapshotPath);
    assertWithin(canonicalHub, canonicalSnapshot);
    if (!(await snapshotHasWeights(canonicalSnapshot))) {
      throw new Error(`Downloaded ${spec.displayName} snapshot is incomplete (missing config or weights).`);
    }

    const marker: WhisperMarkerFile = {
      schemaVersion: 1,
      managed: true,
      modelId: spec.id,
      backend: payload.backend,
      repo: payload.repo,
      snapshotPath: canonicalSnapshot,
      installedAtUtc: new Date().toISOString(),
    };
    await writeJsonAtomic(join(markerRoot, `${spec.id}.json`), marker);

    const currentActive = await readConfiguredWhisperModel(componentsDataRoot);
    if (currentActive === "small") {
      await writeConfiguredWhisperModel(componentsDataRoot, spec.id);
    }

    progress(installOptions.onProgress, 100, `${spec.displayName} is ready.`);
    return {
      modelId: spec.id,
      backend: payload.backend,
      repo: payload.repo,
      snapshotPath: canonicalSnapshot,
      pythonPath,
    };
  };

  const remove = async (componentId: OptionalWhisperComponentId) => {
    const spec = whisperSpecByComponentId(componentId);
    const repo = whisperRepoForPlatform(spec, platform, arch);
    const markerPath = join(markerRoot, `${spec.id}.json`);
    const repoCacheDir = join(hfHubCache, hfCacheFolderName(repo));
    let removedAny = false;

    if (await pathExistsNoFollow(markerPath)) {
      const canonicalMarkers = await realpath(markerRoot);
      const canonicalMarker = await realpath(markerPath);
      assertWithin(canonicalMarkers, canonicalMarker);
      await rm(markerPath, { force: true });
      removedAny = true;
    }

    if (await pathExistsNoFollow(repoCacheDir)) {
      const info = await lstat(repoCacheDir);
      if (info.isSymbolicLink()) throw new Error("Whisper model cache directory must not be a symbolic link.");
      const canonicalHub = await realpath(hfHubCache);
      const canonicalRepoDir = await realpath(repoCacheDir);
      assertWithin(canonicalHub, canonicalRepoDir);
      await rm(repoCacheDir, { recursive: true, force: true });
      removedAny = true;
    }

    const currentActive = await readConfiguredWhisperModel(componentsDataRoot);
    if (currentActive === spec.id) {
      await writeConfiguredWhisperModel(componentsDataRoot, "small");
    }

    return {
      succeeded: true,
      summary: removedAny ? `Removed ${spec.displayName}.` : `${spec.displayName} was not installed.`,
      detail: currentActive === spec.id
        ? "Removed cached model files and reset active Whisper model to Whisper Small."
        : "Removed cached Whisper model files; user audio and projects were kept.",
    };
  };

  return {
    isOptionalComponentId: isOptionalWhisperComponentId,
    displayName: componentId => isOptionalWhisperComponentId(componentId) ? whisperSpecByComponentId(componentId).displayName : componentId,
    configuration,
    activeModel,
    setActiveModel,
    install,
    remove,
  };
}

export async function queryWhisperModels(options: Pick<WhisperModelsOptions, "componentsDataRoot" | "creativeDataRoot" | "platform" | "arch">): Promise<WhisperConfiguration> {
  return createWhisperModelsController(options).configuration();
}

function isMlxPlatform(platform: NodeJS.Platform, arch: string): boolean {
  return platform === "darwin" && arch === "arm64";
}

async function pathExistsNoFollow(path: string): Promise<boolean> {
  try {
    await lstat(path);
    return true;
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return false;
    throw error;
  }
}

async function assertRegularFile(path: string, message: string): Promise<void> {
  try {
    const info = await lstat(path);
    if (!info.isFile() || info.isSymbolicLink()) throw new Error(message);
  } catch {
    throw new Error(message);
  }
}

async function snapshotHasWeights(directory: string): Promise<boolean> {
  let entries: string[];
  try {
    entries = await readdir(directory);
  } catch {
    return false;
  }
  const hasConfig = entries.includes("config.json");
  const hasWeights = entries.some(name => name === "model.bin" || name === "weights.npz" || name.endsWith(".safetensors"));
  return hasConfig && hasWeights;
}

async function hasValidMarker(markerPath: string, hfHubCache: string, modelId: WhisperModelId, repo: string): Promise<boolean> {
  try {
    const info = await lstat(markerPath);
    if (!info.isFile() || info.isSymbolicLink() || info.size > MAX_JSON_BYTES) return false;
    const marker = JSON.parse(await readFile(markerPath, "utf8")) as Partial<WhisperMarkerFile>;
    if (marker.schemaVersion !== 1 || marker.managed !== true || marker.modelId !== modelId || marker.repo !== repo || typeof marker.snapshotPath !== "string" || !isAbsolute(marker.snapshotPath)) {
      return false;
    }
    const snapInfo = await lstat(marker.snapshotPath);
    if (!snapInfo.isDirectory() || snapInfo.isSymbolicLink()) return false;
    const [canonicalHub, canonicalSnap] = await Promise.all([realpath(hfHubCache), realpath(marker.snapshotPath)]);
    if (!isWithin(canonicalHub, canonicalSnap)) return false;
    return await snapshotHasWeights(canonicalSnap);
  } catch {
    return false;
  }
}

async function hasValidHfSnapshot(hfHubCache: string, repo: string): Promise<boolean> {
  const snapshotsDir = join(hfHubCache, hfCacheFolderName(repo), "snapshots");
  try {
    const dirInfo = await lstat(snapshotsDir);
    if (!dirInfo.isDirectory() || dirInfo.isSymbolicLink()) return false;
    const canonicalHub = await realpath(hfHubCache);
    const canonicalSnapshots = await realpath(snapshotsDir);
    if (!isWithin(canonicalHub, canonicalSnapshots)) return false;
    const entries = await readdir(canonicalSnapshots);
    for (const entry of entries) {
      const candidate = join(canonicalSnapshots, entry);
      const info = await lstat(candidate);
      if (!info.isDirectory() || info.isSymbolicLink()) continue;
      if (await snapshotHasWeights(candidate)) return true;
    }
    return false;
  } catch {
    return false;
  }
}

function parseDownloadPayload(stdout: string): { model: string; backend: string; repo: string; snapshotPath: string } {
  const trimmed = stdout.trim();
  let parsed: Record<string, unknown>;
  try {
    parsed = JSON.parse(trimmed) as Record<string, unknown>;
  } catch {
    throw new Error(`Whisper download returned invalid JSON: ${trimmed.slice(0, 300)}`);
  }
  if (typeof parsed.error === "string") throw new Error(parsed.error);
  if (typeof parsed.model !== "string" || typeof parsed.backend !== "string" || typeof parsed.repo !== "string" || typeof parsed.snapshotPath !== "string" || !isAbsolute(parsed.snapshotPath)) {
    throw new Error("Whisper download returned incomplete metadata.");
  }
  return { model: parsed.model, backend: parsed.backend, repo: parsed.repo, snapshotPath: parsed.snapshotPath };
}

function tryParseJsonError(stdout: string): string | undefined {
  try {
    const parsed = JSON.parse(stdout.trim()) as { error?: unknown };
    return typeof parsed.error === "string" ? parsed.error : undefined;
  } catch {
    return undefined;
  }
}

function isWithin(root: string, target: string): boolean {
  const rel = relative(root, target);
  return rel !== "" && rel !== ".." && !rel.startsWith(`..${sep}`) && !isAbsolute(rel);
}

function assertWithin(root: string, target: string): void {
  if (!isWithin(root, target)) throw new Error("Whisper model path escapes its managed directory.");
}

async function writeJsonAtomic(path: string, value: unknown): Promise<void> {
  await mkdir(dirname(path), { recursive: true });
  try {
    const info = await lstat(path);
    if (!info.isFile() || info.isSymbolicLink()) throw new Error("Managed Whisper config path must not be a symbolic link.");
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
  }
  const temporary = `${path}.${randomUUID()}.tmp`;
  await writeFile(temporary, JSON.stringify(value, null, 2), { encoding: "utf8", mode: 0o600 });
  try {
    await rename(temporary, path);
  } catch (error) {
    await rm(temporary, { force: true });
    throw error;
  }
}

function progress(callback: ((progress: number, detail: string) => void) | undefined, value: number, detail: string): void {
  try { callback?.(Math.min(100, Math.max(0, value)), detail); } catch {}
}

function throwIfAborted(signal?: AbortSignal): void {
  if (!signal?.aborted) return;
  const error = new Error("Whisper model installation was cancelled.");
  error.name = "AbortError";
  throw error;
}

async function runProcess(file: string, args: string[], options: WhisperProcessOptions): Promise<{ stdout: string; stderr: string; code: number }> {
  throwIfAborted(options.signal);
  return new Promise((resolveResult, rejectResult) => {
    let child: ChildProcess;
    try {
      child = spawn(file, args, {
        env: options.env,
        detached: process.platform !== "win32",
        windowsHide: true,
        shell: false,
        stdio: ["ignore", "pipe", "pipe"],
      });
    } catch (error) {
      rejectResult(error);
      return;
    }
    let stdout = "";
    let stderr = "";
    let aborted = false;
    let timedOut = false;
    let timeout: ReturnType<typeof setTimeout> | undefined;
    const terminate = () => {
      if (!child.pid) return;
      if (process.platform === "win32") {
        const killer = spawn("taskkill.exe", ["/PID", String(child.pid), "/T", "/F"], { windowsHide: true, shell: false, stdio: "ignore" });
        killer.unref();
      } else {
        try { process.kill(-child.pid, "SIGTERM"); } catch { try { child.kill("SIGTERM"); } catch {} }
        const timer = setTimeout(() => {
          try { process.kill(-child.pid!, "SIGKILL"); } catch { try { child.kill("SIGKILL"); } catch {} }
        }, 1500);
        timer.unref();
      }
    };
    const onAbort = () => { aborted = true; terminate(); };
    options.signal?.addEventListener("abort", onAbort, { once: true });
    if (options.timeoutMs && options.timeoutMs > 0) {
      timeout = setTimeout(() => { timedOut = true; terminate(); }, options.timeoutMs);
    }
    child.stdout?.on("data", (chunk: Buffer) => {
      const text = chunk.toString("utf8");
      stdout = (stdout + text).slice(-MAX_OUTPUT_BYTES);
      try { options.onOutput?.("stdout", text); } catch {}
    });
    child.stderr?.on("data", (chunk: Buffer) => {
      const text = chunk.toString("utf8");
      stderr = (stderr + text).slice(-MAX_OUTPUT_BYTES);
      try { options.onOutput?.("stderr", text); } catch {}
    });
    child.once("error", error => {
      options.signal?.removeEventListener("abort", onAbort);
      if (timeout) clearTimeout(timeout);
      rejectResult(error);
    });
    child.once("close", code => {
      options.signal?.removeEventListener("abort", onAbort);
      if (timeout) clearTimeout(timeout);
      if (aborted || options.signal?.aborted) {
        const error = new Error("Whisper model installation was cancelled.");
        error.name = "AbortError";
        rejectResult(error);
      } else if (timedOut) {
        rejectResult(new Error(`${file} exceeded its ${options.timeoutMs} ms time limit.`));
      } else {
        resolveResult({ stdout, stderr, code: code ?? -1 });
      }
    });
    if (options.signal?.aborted) onAbort();
  });
}
