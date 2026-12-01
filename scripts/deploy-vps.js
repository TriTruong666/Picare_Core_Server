#!/usr/bin/env node
"use strict";

const { execFileSync, spawn, spawnSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const REPO_ROOT = path.resolve(__dirname, "..");

const CONFIG = {
  sshHost: process.env.DEPLOY_SSH_HOST || "vps",
  sshKey: process.env.DEPLOY_SSH_KEY || path.join(os.homedir(), ".ssh", "laptop_it_picare"),
  branch: process.env.DEPLOY_BRANCH || "main",
  "appName": "Picare Core Hub Server",
  "remoteDir": "/home/tritruong/projects/picare-hub/server/hub",
  "composeFile": "docker-compose.prod.yml",
  "composeProject": "hub",
  "releaseEnvVar": null,
  "builds": [
    {
      "target": null,
      "imageRepo": "picare-hub-server",
      "envVar": "PICARE_HUB_SERVER_IMAGE"
    }
  ],
  "services": [
    {
      "service": "picare-hub-server",
      "container": "picare-hub-server",
      "imageRepo": "picare-hub-server"
    },
    {
      "service": "picare-storage-small-worker",
      "container": "picare-storage-small-worker",
      "imageRepo": "picare-hub-server"
    },
    {
      "service": "picare-storage-video-worker",
      "container": "picare-storage-video-worker",
      "imageRepo": "picare-hub-server"
    },
    {
      "service": "picare-storage-merge-worker",
      "container": "picare-storage-merge-worker",
      "imageRepo": "picare-hub-server"
    }
  ],
  "infraCompose": null,
  "requireExistingEnv": true,
  "requiredRemoteFiles": [],
  "syncFiles": [
    "docker-compose.prod.yml"
  ],
  "noDeps": true,
  "health": {
    "mode": "docker-exec-http",
    "container": "picare-hub-server",
    "url": "http://127.0.0.1:1905/health",
    "retries": 30,
    "intervalSec": 2
  },
  "publicHealthUrl": "https://core.picare.vn/health",
  "nginxContainer": "nginx-gateway",
  "keepImages": 3,
  "syntaxPaths": [
    "server.js",
    "worker.js",
    "src"
  ],
  "testScript": "test:ci",
  "localBuildCheck": false,
  "buildEnvFile": null,
  "defaultBuildEnv": {},
  "requiredBuildEnv": [],
  "buildArgKeys": []
};

const args = new Set(process.argv.slice(2));
const DRY_RUN = args.has("--dry-run");
const SKIP_TESTS = args.has("--skip-tests");
const NO_PUSH = args.has("--no-push");

if (args.has("--help") || args.has("-h")) {
  console.log(`
Usage: npm run deploy:vps [-- [options]]

Options:
  --dry-run      Run clean/git check, SSH check, syntax/test/build gate only (no push/deploy)
  --skip-tests   Skip local syntax/test/build gate (emergency hotfix only)
  --no-push      Skip 'git push origin ${CONFIG.branch}'
  -h, --help     Show this help message

Environment overrides:
  DEPLOY_SSH_HOST   SSH host alias (default: ${CONFIG.sshHost})
  DEPLOY_SSH_KEY    Path to SSH private key (default: ${CONFIG.sshKey})
  DEPLOY_BRANCH     Branch to deploy (default: ${CONFIG.branch})
`);
  process.exit(0);
}

const USE_COLOR = process.stdout.isTTY && !process.env.NO_COLOR;
const c = {
  bold: (s) => (USE_COLOR ? `\x1b[1m${s}\x1b[0m` : s),
  cyan: (s) => (USE_COLOR ? `\x1b[36m${s}\x1b[0m` : s),
  green: (s) => (USE_COLOR ? `\x1b[32m${s}\x1b[0m` : s),
  yellow: (s) => (USE_COLOR ? `\x1b[33m${s}\x1b[0m` : s),
  red: (s) => (USE_COLOR ? `\x1b[31m${s}\x1b[0m` : s),
  dim: (s) => (USE_COLOR ? `\x1b[2m${s}\x1b[0m` : s),
};

const formatDuration = (ms) => {
  const totalSec = ms / 1000;
  if (totalSec < 60) return `${totalSec.toFixed(1)}s`;
  const mins = Math.floor(totalSec / 60);
  const secs = (totalSec % 60).toFixed(1);
  return `${mins}m ${secs}s`;
};

const formatBytes = (bytes) => {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
};

const stepBanner = (step, total, title) => {
  console.log(`\n${c.bold(c.cyan(`[${step}/${total}] ${title}`))}`);
  console.log(c.dim("─".repeat(64)));
};

const ok = (msg) => console.log(`${c.green("[OK]")} ${msg}`);
const warn = (msg) => console.log(`${c.yellow("[WARN]")} ${msg}`);
const fail = (msg) => {
  console.error(`\n${c.red("[ERROR]")} ${msg}`);
  process.exit(1);
};

const runCapture = (cmd, cmdArgs, options = {}) => {
  return execFileSync(cmd, cmdArgs, {
    cwd: REPO_ROOT,
    encoding: "utf8",
    stdio: ["ignore", "pipe", "pipe"],
    ...options,
  }).trim();
};

const runInherit = (cmd, cmdArgs, options = {}) => {
  const display = [cmd, ...cmdArgs].join(" ");
  console.log(c.dim(`$ ${display}`));
  const result = spawnSync(cmd, cmdArgs, {
    cwd: REPO_ROOT,
    stdio: "inherit",
    ...options,
  });
  if (result.error) throw result.error;
  if (result.status !== 0) {
    throw new Error(`Command exited with code ${result.status}: ${display}`);
  }
};

const getSshBaseArgs = () => {
  const sshArgs = [];
  if (CONFIG.sshKey && fs.existsSync(CONFIG.sshKey)) {
    sshArgs.push("-i", CONFIG.sshKey, "-o", "IdentitiesOnly=yes");
  }
  sshArgs.push(
    "-o",
    "BatchMode=yes",
    "-o",
    "StrictHostKeyChecking=yes",
    "-o",
    "ConnectTimeout=10",
    "-o",
    "ServerAliveInterval=30",
    "-o",
    "ServerAliveCountMax=6",
  );
  return sshArgs;
};

const shellQuote = (arg) => `'${String(arg).replace(/'/g, "'\\''")}'`;

const sshCapture = (remoteCommand) => {
  return runCapture("ssh", [...getSshBaseArgs(), CONFIG.sshHost, remoteCommand]);
};

const sshBashInherit = (scriptContent, scriptArgs = []) => {
  const remoteCmd = [
    "bash",
    "-s",
    "--",
    ...scriptArgs.map(shellQuote),
  ].join(" ");
  const sshArgs = [
    ...getSshBaseArgs(),
    CONFIG.sshHost,
    remoteCmd,
  ];
  const result = spawnSync("ssh", sshArgs, {
    cwd: REPO_ROOT,
    input: scriptContent,
    stdio: ["pipe", "inherit", "inherit"],
  });
  if (result.error) throw result.error;
  if (result.status !== 0) {
    throw new Error(`Remote SSH script failed with exit code ${result.status}`);
  }
};

const parseDotEnv = (content) => {
  const result = {};
  for (const rawLine of content.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line || line.startsWith("#")) continue;
    const eqIdx = line.indexOf("=");
    if (eqIdx <= 0) continue;
    const key = line.slice(0, eqIdx).trim();
    let val = line.slice(eqIdx + 1).trim();
    if (
      (val.startsWith('"') && val.endsWith('"')) ||
      (val.startsWith("'") && val.endsWith("'"))
    ) {
      val = val.slice(1, -1);
    }
    if (key) result[key] = val;
  }
  return result;
};

const resolveBuildEnv = () => {
  const merged = { ...(CONFIG.defaultBuildEnv || {}) };
  if (CONFIG.buildEnvFile) {
    const filePath = path.resolve(REPO_ROOT, CONFIG.buildEnvFile);
    if (fs.existsSync(filePath)) {
      Object.assign(merged, parseDotEnv(fs.readFileSync(filePath, "utf8")));
    }
  }
  for (const key of [
    ...(CONFIG.requiredBuildEnv || []),
    ...(CONFIG.buildArgKeys || []),
  ]) {
    if (process.env[key]) merged[key] = process.env[key];
  }
  const missing = (CONFIG.requiredBuildEnv || []).filter(
    (k) => !merged[k] || !String(merged[k]).trim(),
  );
  if (missing.length > 0) {
    fail(
      `Missing required build env key(s): ${missing.join(", ")}. Set them in ${CONFIG.buildEnvFile || "environment"} before deploying.`,
    );
  }
  return merged;
};

const serializeDotEnv = (envMap) => {
  return (
    Object.entries(envMap)
      .map(([k, v]) => `${k}=${String(v).replace(/\r?\n/g, "")}`)
      .join("\n") + "\n"
  );
};

const uploadFileToVps = (remotePath, content) => {
  const sshArgs = [
    ...getSshBaseArgs(),
    CONFIG.sshHost,
    `umask 077 && cat > '${remotePath}'`,
  ];
  const result = spawnSync("ssh", sshArgs, {
    cwd: REPO_ROOT,
    input: content,
    stdio: ["pipe", "inherit", "pipe"],
    encoding: "utf8",
  });
  if (result.error) throw result.error;
  if (result.status !== 0) {
    throw new Error(
      `Failed uploading file to ${remotePath}: ${(result.stderr || "").trim()}`,
    );
  }
};

const collectJsFiles = (targetPaths) => {
  const files = [];
  const walk = (entryPath) => {
    const abs = path.resolve(REPO_ROOT, entryPath);
    if (!fs.existsSync(abs)) return;
    const stat = fs.statSync(abs);
    if (stat.isFile()) {
      if (/\.(c|m)?js$/.test(abs)) files.push(abs);
      return;
    }
    if (stat.isDirectory()) {
      for (const name of fs.readdirSync(abs)) {
        if (name === "node_modules" || name === ".git") continue;
        walk(path.join(abs, name));
      }
    }
  };
  for (const p of targetPaths || []) walk(p);
  return files.sort();
};

const uploadGitArchiveToVps = (remoteBuildDir) => {
  return new Promise((resolve, reject) => {
    const start = Date.now();
    let totalBytes = 0;

    const gitArchive = spawn("git", ["archive", "--format=tar", "HEAD"], {
      cwd: REPO_ROOT,
      stdio: ["ignore", "pipe", "pipe"],
    });
    const gzip = spawn("gzip", ["-1"], {
      stdio: ["pipe", "pipe", "pipe"],
    });
    const ssh = spawn(
      "ssh",
      [...getSshBaseArgs(), CONFIG.sshHost, `tar -xzf - -C '${remoteBuildDir}'`],
      {
        stdio: ["pipe", "inherit", "pipe"],
      },
    );

    let errText = "";
    gitArchive.stderr.on("data", (d) => (errText += d.toString()));
    gzip.stderr.on("data", (d) => (errText += d.toString()));
    ssh.stderr.on("data", (d) => (errText += d.toString()));

    gitArchive.stdout.pipe(gzip.stdin);
    gzip.stdout.on("data", (chunk) => {
      totalBytes += chunk.length;
    });
    gzip.stdout.pipe(ssh.stdin);

    const exits = { git: null, gzip: null, ssh: null };
    let settled = false;
    const finish = (err) => {
      if (settled) return;
      settled = true;
      if (err) return reject(err);
      resolve({ bytes: totalBytes, elapsedMs: Date.now() - start });
    };

    const checkDone = () => {
      if (exits.git === null || exits.gzip === null || exits.ssh === null) return;
      if (exits.git !== 0 || exits.gzip !== 0 || exits.ssh !== 0) {
        return finish(
          new Error(
            `Archive upload failed (git=${exits.git}, gzip=${exits.gzip}, ssh=${exits.ssh}): ${errText.trim()}`,
          ),
        );
      }
      finish();
    };

    gitArchive.on("error", finish);
    gzip.on("error", finish);
    ssh.on("error", finish);
    gitArchive.on("close", (code) => {
      exits.git = code;
      checkDone();
    });
    gzip.on("close", (code) => {
      exits.gzip = code;
      checkDone();
    });
    ssh.on("close", (code) => {
      exits.ssh = code;
      checkDone();
    });
  });
};

const REMOTE_BUILD_SCRIPT = [
  'set -Eeuo pipefail',
  '',
  'BUILD_DIR=$1',
  'BUILD_SPECS_B64=$2',
  'BUILD_ARG_KEYS_CSV=$3',
  'FULL_SHA=$4',
  'GIT_REMOTE=$5',
  'DEPLOY_AT=$6',
  '',
  '[[ "$BUILD_DIR" =~ ^/tmp/picare-deploy-[A-Za-z0-9._-]+$ ]] || { echo "Invalid BUILD_DIR: $BUILD_DIR" >&2; exit 2; }',
  '[[ -f "$BUILD_DIR/Dockerfile" ]] || { echo "Missing Dockerfile in archive" >&2; exit 2; }',
  '',
  'echo "Build context: $BUILD_DIR"',
  'echo "Host arch:     $(uname -m)"',
  '',
  'python3 - "$BUILD_DIR" "$BUILD_SPECS_B64" "$BUILD_ARG_KEYS_CSV" "$FULL_SHA" "$GIT_REMOTE" "$DEPLOY_AT" <<\'PY\'',
  'import base64, json, os, subprocess, sys',
  '',
  'build_dir, specs_b64, arg_keys_csv, full_sha, git_remote, deploy_at = sys.argv[1:7]',
  'specs = json.loads(base64.b64decode(specs_b64).decode("utf-8"))',
  'arg_keys = [k for k in arg_keys_csv.split(",") if k]',
  '',
  'env = os.environ.copy()',
  'env["DOCKER_BUILDKIT"] = "1"',
  'env_file = os.path.join(build_dir, ".env.production")',
  'if os.path.isfile(env_file):',
  '    with open(env_file, "r", encoding="utf-8") as f:',
  '        for raw in f:',
  '            line = raw.strip()',
  '            if not line or line.startswith("#") or "=" not in line:',
  '                continue',
  '            k, v = line.split("=", 1)',
  '            k = k.strip()',
  '            v = v.strip()',
  '            if k:',
  '                env[k] = v',
  '',
  'for idx, spec in enumerate(specs, start=1):',
  '    target = spec.get("target")',
  '    image_tag = spec["imageTag"]',
  '    image_latest = spec["imageLatest"]',
  '    target_label = target or "default"',
  '    print(f"\\n--- Docker build {idx}/{len(specs)}: target={target_label} -> {image_tag} ---", flush=True)',
  '    cmd = [',
  '        "docker", "build",',
  '        "--progress=plain",',
  '        "--label", f"org.opencontainers.image.revision={full_sha}",',
  '        "--label", f"org.opencontainers.image.source={git_remote}",',
  '        "--label", "com.picare.deploy.mode=deploy-vps",',
  '        "--label", f"com.picare.deploy.at={deploy_at}",',
  '    ]',
  '    if target:',
  '        cmd.extend(["--target", target])',
  '    for key in arg_keys:',
  '        cmd.extend(["--build-arg", key])',
  '    cmd.extend(["-t", image_tag, "-t", image_latest, "-f", os.path.join(build_dir, "Dockerfile"), build_dir])',
  '    res = subprocess.run(cmd, env=env)',
  '    if res.returncode != 0:',
  '        sys.exit(res.returncode)',
  '    img_id = subprocess.check_output(["docker", "image", "inspect", "--format", "{{.Id}}", image_tag], text=True).strip()',
  '    img_size = int(subprocess.check_output(["docker", "image", "inspect", "--format", "{{.Size}}", image_tag], text=True).strip())',
  '    print(f"[OK] Built {image_tag} ({img_size / 1048576:.1f} MB) id={img_id}", flush=True)',
  'PY',
].join("\n");

const REMOTE_DEPLOY_SCRIPT = [
  'set -Eeuo pipefail',
  '',
  'BUILD_DIR=$1',
  'DEPLOY_SPEC_B64=$2',
  '',
  '[[ "$BUILD_DIR" =~ ^/tmp/picare-deploy-[A-Za-z0-9._-]+$ ]] || { echo "Invalid BUILD_DIR: $BUILD_DIR" >&2; exit 2; }',
  '',
  'python3 - "$BUILD_DIR" "$DEPLOY_SPEC_B64" <<\'PY\'',
  'import base64, fcntl, filecmp, json, os, shutil, subprocess, sys, tempfile, time',
  '',
  'build_dir = sys.argv[1]',
  'spec = json.loads(base64.b64decode(sys.argv[2]).decode("utf-8"))',
  '',
  'remote_dir = spec["remoteDir"]',
  'compose_file = spec["composeFile"]',
  'compose_project = spec["composeProject"]',
  'services = spec["services"]',
  'builds = spec["builds"]',
  'deploy_env = spec["deployEnv"]',
  'rollback_env = spec["rollbackEnv"]',
  'infra_compose = spec.get("infraCompose")',
  'require_existing_env = spec.get("requireExistingEnv", True)',
  'required_remote_files = spec.get("requiredRemoteFiles") or []',
  'sync_files = spec.get("syncFiles") or []',
  'health = spec["health"]',
  'no_deps = spec.get("noDeps", True)',
  'nginx_container = spec.get("nginxContainer")',
  'keep_images = int(spec.get("keepImages", 3))',
  'full_sha = spec["fullSha"]',
  'short_sha = spec["shortSha"]',
  'actor = spec["actor"]',
  'local_host = spec["localHost"]',
  'app_label = spec["appLabel"]',
  '',
  'def run(cmd, env=None, check=True, capture=False):',
  '    return subprocess.run(cmd, cwd=remote_dir, env=env, check=check, text=True, capture_output=capture)',
  '',
  'def log_sys(msg):',
  '    subprocess.run(["logger", "-t", "picare-vps-deploy", "--", msg], check=False)',
  '',
  'if not os.path.isdir(remote_dir):',
  '    sys.exit(f"Remote directory does not exist: {remote_dir}")',
  '',
  'env_path = os.path.join(remote_dir, ".env")',
  'if require_existing_env and (not os.path.isfile(env_path) or os.path.getsize(env_path) == 0):',
  '    sys.exit(f"Missing or empty runtime .env on VPS: {env_path}")',
  '',
  'for req_rel in required_remote_files:',
  '    req_abs = os.path.join(remote_dir, req_rel)',
  '    if not os.path.isfile(req_abs) or os.path.getsize(req_abs) == 0:',
  '        sys.exit(f"Missing or empty required file on VPS: {req_abs}")',
  '',
  'lock_path = os.path.join(remote_dir, ".deploy.lock")',
  'lock_fd = open(lock_path, "w")',
  'try:',
  '    fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)',
  'except BlockingIOError:',
  '    sys.exit(f"Another deploy is currently in progress ({lock_path}).")',
  '',
  'new_image_ids = {}',
  'for b in builds:',
  '    img_id = run(["docker", "image", "inspect", "--format", "{{.Id}}", b["imageTag"]], capture=True).stdout.strip()',
  '    new_image_ids[b["imageRepo"]] = img_id',
  '',
  'prev_images = {}',
  'has_rollback = False',
  'tagged_rollback_repos = set()',
  'for svc in services:',
  '    cname = svc["container"]',
  '    r = run(["docker", "inspect", "--format", "{{.Image}}|{{.Config.Image}}", cname], check=False, capture=True)',
  '    if r.returncode == 0 and "|" in r.stdout:',
  '        pid, pref = r.stdout.strip().split("|", 1)',
  '        prev_images[cname] = pid',
  '        print(f"Previous {cname}: {pref} ({pid[:19]})", flush=True)',
  '        if svc["rollbackTag"] not in tagged_rollback_repos:',
  '            run(["docker", "image", "tag", pid, svc["rollbackTag"]])',
  '            tagged_rollback_repos.add(svc["rollbackTag"])',
  '        has_rollback = True',
  '    else:',
  '        print(f"No existing container found for {cname} (fresh start).", flush=True)',
  '',
  'backup_files = []',
  'for rel in sync_files:',
  '    src = os.path.join(build_dir, rel)',
  '    dst = os.path.join(remote_dir, rel)',
  '    if not os.path.isfile(src):',
  '        continue',
  '    if os.path.isfile(dst):',
  '        if not filecmp.cmp(src, dst, shallow=False):',
  '            bak = dst + ".deploy-bak"',
  '            shutil.copy2(dst, bak)',
  '            backup_files.append(rel)',
  '            shutil.copyfile(src, dst)',
  '            print(f"Updated {rel} from git archive (backup saved).", flush=True)',
  '        else:',
  '            print(f"Config file {rel} unchanged.", flush=True)',
  '    else:',
  '        os.makedirs(os.path.dirname(dst), exist_ok=True)',
  '        shutil.copyfile(src, dst)',
  '        print(f"Created {rel} from git archive.", flush=True)',
  '',
  'if infra_compose:',
  '    infra_proj = infra_compose["project"]',
  '    infra_file = infra_compose["file"]',
  '    print(f"Ensuring infra stack ({infra_proj}) is up...", flush=True)',
  '    run(["docker", "compose", "-p", infra_proj, "-f", infra_file, "config", "--quiet"])',
  '    run(["docker", "compose", "-p", infra_proj, "-f", infra_file, "up", "-d", "--wait", "--wait-timeout", "180"])',
  '',
  'def compose_up(env_overrides, wait_timeout=None):',
  '    env = os.environ.copy()',
  '    env.update(env_overrides)',
  '    cmd = ["docker", "compose", "-p", compose_project, "-f", compose_file, "up", "-d", "--force-recreate", "--pull", "never"]',
  '    if no_deps:',
  '        cmd.append("--no-deps")',
  '    if wait_timeout:',
  '        cmd.extend(["--wait", "--wait-timeout", str(wait_timeout)])',
  '    cmd.extend([s["service"] for s in services])',
  '    return run(cmd, env=env, check=False)',
  '',
  'def verify_containers(expected_by_container):',
  '    for svc in services:',
  '        cname = svc["container"]',
  '        expected_id = expected_by_container.get(cname)',
  '        r = run(["docker", "inspect", "--format", "{{.Image}}|{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}", cname], check=False, capture=True)',
  '        if r.returncode != 0:',
  '            print(f"Container {cname} not found after up!", file=sys.stderr, flush=True)',
  '            return False',
  '        actual_id, state, hstatus = r.stdout.strip().split("|", 2)',
  '        if expected_id and actual_id != expected_id:',
  '            print(f"Image mismatch on {cname}: expected={expected_id} actual={actual_id}", file=sys.stderr, flush=True)',
  '            return False',
  '        if state != "running":',
  '            print(f"Container {cname} is not running (state={state})", file=sys.stderr, flush=True)',
  '            return False',
  '        if health["mode"] == "compose-wait" and hstatus not in ("healthy", "none"):',
  '            print(f"Container {cname} health={hstatus}", file=sys.stderr, flush=True)',
  '            return False',
  '    return True',
  '',
  'def poll_http_health(expected_by_container):',
  '    mode = health["mode"]',
  '    if mode == "compose-wait":',
  '        if not verify_containers(expected_by_container):',
  '            return False',
  '        time.sleep(2)',
  '        return verify_containers(expected_by_container)',
  '    retries = int(health.get("retries", 30))',
  '    interval = int(health.get("intervalSec", 2))',
  '    url = health["url"]',
  '    hc_container = health.get("container")',
  '    def probe():',
  '        if mode == "http":',
  '            return run(["curl", "-fsS", "--max-time", "3", url], check=False, capture=True)',
  '        node_code = f"require(\'http\').get({url!r}, r => {{ let b=\'\'; r.on(\'data\', c => b += c); r.on(\'end\', () => {{ if (r.statusCode === 200) {{ console.log(b); process.exit(0); }} process.exit(1); }}); }}).on(\'error\', () => process.exit(1))"',
  '        return run(["docker", "exec", hc_container, "node", "-e", node_code], check=False, capture=True)',
  '    for attempt in range(1, retries + 1):',
  '        for svc in services:',
  '            cname = svc["container"]',
  '            st = run(["docker", "inspect", "--format", "{{.State.Status}}", cname], check=False, capture=True).stdout.strip()',
  '            if st in ("exited", "dead"):',
  '                print(f"Container {cname} exited prematurely (status={st}) at attempt {attempt}.", file=sys.stderr, flush=True)',
  '                return False',
  '        p = probe()',
  '        if p.returncode == 0:',
  '            print(f"Health check passed (attempt {attempt}/{retries}): {p.stdout.strip()}", flush=True)',
  '            time.sleep(2)',
  '            p2 = probe()',
  '            if p2.returncode == 0 and verify_containers(expected_by_container):',
  '                print(f"Health stability check passed: {p2.stdout.strip()}", flush=True)',
  '                return True',
  '        print(f"Waiting for {url} ({attempt}/{retries})...", flush=True)',
  '        time.sleep(interval)',
  '    print(f"Health check timed out after {retries * interval}s.", file=sys.stderr, flush=True)',
  '    return False',
  '',
  'def do_rollback():',
  '    print("\\n=== DEPLOY FAILED - CONTAINER LOGS (last 60 lines each) ===", file=sys.stderr, flush=True)',
  '    for svc in services:',
  '        cname = svc["container"]',
  '        print(f"--- logs: {cname} ---", file=sys.stderr, flush=True)',
  '        run(["docker", "logs", "--tail", "60", cname], check=False)',
  '    print("===========================================================", file=sys.stderr, flush=True)',
  '    for rel in backup_files:',
  '        bak = os.path.join(remote_dir, rel + ".deploy-bak")',
  '        if os.path.isfile(bak):',
  '            os.replace(bak, os.path.join(remote_dir, rel))',
  '            print(f"Restored backup of {rel}", file=sys.stderr, flush=True)',
  '    if has_rollback:',
  '        print("Rolling back service(s) to previous image(s)...", file=sys.stderr, flush=True)',
  '        wt = health.get("timeoutSec") if health["mode"] == "compose-wait" else None',
  '        r = compose_up(rollback_env, wait_timeout=wt)',
  '        if r.returncode == 0 and poll_http_health(prev_images):',
  '            print("[ROLLBACK OK] Previous version is healthy again.", file=sys.stderr, flush=True)',
  '            log_sys(f"app={app_label} status=ROLLBACK_OK failed_commit={short_sha}")',
  '        else:',
  '            print("[ROLLBACK FAILED] Previous container failed health check! Manual intervention required.", file=sys.stderr, flush=True)',
  '            log_sys(f"app={app_label} status=ROLLBACK_FAILED failed_commit={short_sha}")',
  '    sys.exit(1)',
  '',
  'expected_new = {svc["container"]: new_image_ids[svc["imageRepo"]] for svc in services}',
  'print("Starting service(s): " + ", ".join(s["service"] for s in services) + " with " + ", ".join(f"{k}={v}" for k, v in deploy_env.items()), flush=True)',
  'wait_timeout = health.get("timeoutSec") if health["mode"] == "compose-wait" else None',
  'up_res = compose_up(deploy_env, wait_timeout=wait_timeout)',
  'if up_res.returncode != 0 or not poll_http_health(expected_new):',
  '    do_rollback()',
  '',
  'for rel in backup_files:',
  '    bak = os.path.join(remote_dir, rel + ".deploy-bak")',
  '    if os.path.exists(bak):',
  '        os.unlink(bak)',
  '',
  'existing_lines = []',
  'if os.path.isfile(env_path):',
  '    with open(env_path, "r", encoding="utf-8") as f:',
  '        existing_lines = f.readlines()',
  'prefixes = tuple(f"{k}=" for k in deploy_env.keys())',
  'filtered = [line for line in existing_lines if not line.startswith(prefixes)]',
  'while filtered and filtered[-1].strip() == "":',
  '    filtered.pop()',
  'if filtered and not filtered[-1].endswith("\\n"):',
  '    filtered[-1] += "\\n"',
  'for k, v in deploy_env.items():',
  '    filtered.append(f"{k}={v}\\n")',
  'fd, tmp_path = tempfile.mkstemp(prefix=".env.tmp.", dir=remote_dir)',
  'try:',
  '    os.fchmod(fd, 0o600)',
  '    with os.fdopen(fd, "w", encoding="utf-8") as f:',
  '        f.writelines(filtered)',
  '    os.replace(tmp_path, env_path)',
  'except Exception:',
  '    if os.path.exists(tmp_path):',
  '        os.unlink(tmp_path)',
  '    raise',
  'print("[OK] Persisted " + ", ".join(f"{k}={v}" for k, v in deploy_env.items()) + " in .env (mode 600).", flush=True)',
  '',
  'if nginx_container:',
  '    ps = run(["docker", "ps", "--format", "{{.Names}}"], capture=True).stdout.splitlines()',
  '    if nginx_container in ps:',
  '        run(["docker", "exec", nginx_container, "nginx", "-t"])',
  '        run(["docker", "exec", nginx_container, "nginx", "-s", "reload"])',
  '        print(f"[OK] Verified and reloaded {nginx_container}.", flush=True)',
  '    else:',
  '        print(f"[WARN] Nginx container \'{nginx_container}\' is not running; skipped reload.", flush=True)',
  '',
  'removed = 0',
  'for b in builds:',
  '    repo = b["imageRepo"]',
  '    keep_id = new_image_ids[repo]',
  '    r = run(["docker", "images", repo, "--format", "{{.CreatedAt}}|{{.Tag}}"], capture=True)',
  '    rows = []',
  '    for line in r.stdout.splitlines():',
  '        if "|" not in line:',
  '            continue',
  '        created, tag = line.split("|", 1)',
  '        if tag in ("<none>", "latest", "vps-latest", "rollback-prev", "vps-rollback-prev"):',
  '            continue',
  '        if not tag.startswith("vps-"):',
  '            continue',
  '        rows.append((created, f"{repo}:{tag}"))',
  '    rows.sort(key=lambda x: x[0], reverse=True)',
  '    for _, old_ref in rows[keep_images:]:',
  '        oi = run(["docker", "image", "inspect", "--format", "{{.Id}}", old_ref], check=False, capture=True).stdout.strip()',
  '        if oi and oi != keep_id:',
  '            if run(["docker", "rmi", old_ref], check=False, capture=True).returncode == 0:',
  '                removed += 1',
  'run(["docker", "image", "prune", "-f"], check=False, capture=True)',
  'print(f"[OK] Cleanup complete (removed {removed} old deploy tag(s); keeping latest {keep_images} per image).", flush=True)',
  '',
  'ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())',
  'imgs_summary = ",".join(b["imageTag"] for b in builds)',
  'with open(os.path.join(remote_dir, ".deploy-history.log"), "a", encoding="utf-8") as hf:',
  '    hf.write(f"{ts} | status=SUCCESS | commit={short_sha} ({full_sha}) | images={imgs_summary} | actor={actor} | from={local_host}\\n")',
  'log_sys(f"app={app_label} status=SUCCESS commit={short_sha} images={imgs_summary} actor={actor}")',
  'PY',
].join("\n");

async function main() {
  const startedAt = Date.now();
  const TOTAL_STEPS = 7;
  let remoteBuildDir = null;

  const cleanupRemoteBuildDir = () => {
    if (!remoteBuildDir) return;
    const dirToDelete = remoteBuildDir;
    remoteBuildDir = null;
    try {
      sshCapture(`rm -rf '${dirToDelete}'`);
    } catch {
      // Best-effort cleanup
    }
  };

  const onSignal = (signal) => {
    console.error(`\nReceived ${signal}, cleaning up temporary files on VPS...`);
    cleanupRemoteBuildDir();
    process.exit(130);
  };
  process.on("SIGINT", onSignal);
  process.on("SIGTERM", onSignal);

  console.log(c.bold("================================================================"));
  console.log(c.bold(`  DEPLOY TO VPS  |  ${CONFIG.appName}`));
  console.log(c.bold("================================================================"));
  if (DRY_RUN) warn("Running in --dry-run mode (no push, build, or VPS changes).");

  try {
    // -----------------------------------------------------------------------
    // [1/7] CLEAN & GIT CHECK + SSH PREFLIGHT
    // -----------------------------------------------------------------------
    stepBanner(1, TOTAL_STEPS, "Clean, Git & SSH preflight check");

    const insideGit = runCapture("git", ["rev-parse", "--is-inside-work-tree"]);
    if (insideGit !== "true") fail("Current directory is not a git repository.");

    const currentBranch = runCapture("git", ["rev-parse", "--abbrev-ref", "HEAD"]);
    if (currentBranch !== CONFIG.branch) {
      fail(
        `Must deploy from branch '${CONFIG.branch}' (current branch: '${currentBranch}').`,
      );
    }

    const dirtyStatus = runCapture("git", ["status", "--porcelain"]);
    if (dirtyStatus) {
      console.error(dirtyStatus);
      fail("Working tree is not clean. Commit or stash all changes before deploying.");
    }
    ok(`Working tree is clean on branch '${currentBranch}'.`);

    runInherit("git", ["fetch", "origin", CONFIG.branch]);
    const counts = runCapture("git", [
      "rev-list",
      "--left-right",
      "--count",
      `origin/${CONFIG.branch}...HEAD`,
    ]);
    const [behind, ahead] = counts.split(/\s+/).map(Number);
    if (behind > 0) {
      fail(
        `Local '${CONFIG.branch}' is behind 'origin/${CONFIG.branch}' by ${behind} commit(s). Run 'git pull --rebase origin ${CONFIG.branch}' first.`,
      );
    }

    const fullSha = runCapture("git", ["rev-parse", "HEAD"]);
    const shortSha = runCapture("git", ["rev-parse", "--short", "HEAD"]);
    const commitSubject = runCapture("git", ["log", "-1", "--pretty=%s"]);
    let gitActor = os.userInfo().username;
    try {
      gitActor = runCapture("git", ["config", "user.name"]) || gitActor;
    } catch {
      // Fallback to OS username
    }
    const gitRemote = runCapture("git", ["remote", "get-url", "origin"]);

    ok(`Commit: ${c.bold(shortSha)} — ${commitSubject}`);
    if (ahead > 0) {
      ok(`Local '${CONFIG.branch}' is ahead of 'origin/${CONFIG.branch}' by ${ahead} commit(s) (will push in step 3).`);
    } else {
      ok(`Local '${CONFIG.branch}' matches 'origin/${CONFIG.branch}'.`);
    }

    const buildEnv = resolveBuildEnv();
    const buildEnvKeys = Object.keys(buildEnv);
    if (buildEnvKeys.length > 0) {
      ok(`Resolved build env keys: ${buildEnvKeys.join(", ")}`);
    }

    const vpsInfo = sshCapture("printf '%s | %s' \"$(hostname)\" \"$(uname -m)\"");
    ok(`SSH connected to '${CONFIG.sshHost}' (${vpsInfo}).`);

    // -----------------------------------------------------------------------
    // [2/7] SYNTAX, TESTS & LOCAL BUILD CHECK (CI GATE)
    // -----------------------------------------------------------------------
    stepBanner(2, TOTAL_STEPS, "Syntax check, unit tests & build gate (CI)");
    if (SKIP_TESTS) {
      warn("Skipping local CI gate (--skip-tests).");
    } else {
      const jsFiles = collectJsFiles(CONFIG.syntaxPaths);
      if (jsFiles.length > 0) {
        for (const file of jsFiles) {
          const check = spawnSync(process.execPath, ["--check", file], {
            stdio: "pipe",
            encoding: "utf8",
          });
          if (check.status !== 0) {
            console.error(check.stderr || check.stdout);
            fail(`Syntax check failed in ${path.relative(REPO_ROOT, file)}`);
          }
        }
        ok(`Syntax check passed (${jsFiles.length} JS file(s)).`);
      }

      if (CONFIG.testScript) {
        const testStart = Date.now();
        runInherit("npm", ["run", CONFIG.testScript]);
        ok(`Unit tests (${CONFIG.testScript}) passed in ${formatDuration(Date.now() - testStart)}.`);
      }

      if (CONFIG.localBuildCheck) {
        const buildCheckStart = Date.now();
        runInherit("npm", ["run", "build"], {
          env: { ...process.env, ...buildEnv },
        });
        ok(`Local production build check passed in ${formatDuration(Date.now() - buildCheckStart)}.`);
      }
    }

    const releaseTag = `vps-${shortSha}`;
    const rollbackReleaseTag = "vps-rollback-prev";
    const resolvedBuilds = CONFIG.builds.map((b) => ({
      target: b.target || null,
      imageRepo: b.imageRepo,
      envVar: b.envVar || null,
      imageTag: `${b.imageRepo}:${releaseTag}`,
      imageLatest: `${b.imageRepo}:vps-latest`,
      rollbackTag: `${b.imageRepo}:${rollbackReleaseTag}`,
    }));

    const deployEnv = {};
    const rollbackEnv = {};
    if (CONFIG.releaseEnvVar) {
      deployEnv[CONFIG.releaseEnvVar] = releaseTag;
      rollbackEnv[CONFIG.releaseEnvVar] = rollbackReleaseTag;
    } else {
      for (const b of resolvedBuilds) {
        deployEnv[b.envVar] = b.imageTag;
        rollbackEnv[b.envVar] = b.rollbackTag;
      }
    }

    const buildByRepo = Object.fromEntries(
      resolvedBuilds.map((b) => [b.imageRepo, b]),
    );
    const resolvedServices = CONFIG.services.map((s) => ({
      service: s.service,
      container: s.container,
      imageRepo: s.imageRepo,
      rollbackTag: buildByRepo[s.imageRepo].rollbackTag,
    }));

    if (DRY_RUN) {
      console.log(`\n${c.green("[DRY-RUN OK]")} Preflight & CI checks passed.`);
      console.log(`  Would push:   origin/${CONFIG.branch} (${ahead} commit(s) ahead)`);
      for (const b of resolvedBuilds) {
        console.log(`  Would build:  ${b.imageTag}${b.target ? ` (target: ${b.target})` : ""}`);
      }
      console.log(`  Would deploy: ${resolvedServices.map((s) => s.service).join(", ")} in ${CONFIG.remoteDir}`);
      console.log(`  Public check: ${CONFIG.publicHealthUrl || "(none)"}`);
      return;
    }

    // -----------------------------------------------------------------------
    // [3/7] GIT PUSH (ORIGIN MAIN)
    // -----------------------------------------------------------------------
    stepBanner(3, TOTAL_STEPS, `Push Git branch '${CONFIG.branch}'`);
    if (NO_PUSH) {
      warn("Skipping git push (--no-push).");
    } else if (ahead > 0) {
      runInherit("git", ["push", "origin", CONFIG.branch]);
      ok(`Pushed ${ahead} commit(s) to origin/${CONFIG.branch}.`);
    } else {
      ok(`origin/${CONFIG.branch} is already up to date at ${shortSha}.`);
    }

    if (!NO_PUSH) {
      const remoteSha = runCapture("git", ["rev-parse", `origin/${CONFIG.branch}`]);
      if (remoteSha !== fullSha) {
        fail(`HEAD (${fullSha}) does not match origin/${CONFIG.branch} (${remoteSha}).`);
      }
      ok(`Verified origin/${CONFIG.branch} == HEAD (${shortSha}).`);
    }

    // -----------------------------------------------------------------------
    // [4/7] UPLOAD CLEAN GIT ARCHIVE TO VPS
    // -----------------------------------------------------------------------
    stepBanner(4, TOTAL_STEPS, "Stream clean Git archive to VPS");
    const slug = CONFIG.composeProject.replace(/[^a-z0-9-]+/gi, "-").toLowerCase();
    remoteBuildDir = sshCapture(`mktemp -d '/tmp/picare-deploy-${slug}-XXXXXX'`);
    if (!/^\/tmp\/picare-deploy-[A-Za-z0-9._-]+$/.test(remoteBuildDir)) {
      fail(`Unexpected remote build directory: ${remoteBuildDir}`);
    }
    const upload = await uploadGitArchiveToVps(remoteBuildDir);
    ok(
      `Uploaded git archive (${formatBytes(upload.bytes)}) to ${remoteBuildDir} in ${formatDuration(upload.elapsedMs)}.`,
    );

    if (buildEnvKeys.length > 0) {
      uploadFileToVps(
        `${remoteBuildDir}/.env.production`,
        serializeDotEnv(buildEnv),
      );
      ok(`Injected ephemeral .env.production into build context (${buildEnvKeys.length} key(s)).`);
    }

    // -----------------------------------------------------------------------
    // [5/7] BUILD DOCKER IMAGE(S) ON VPS
    // -----------------------------------------------------------------------
    stepBanner(
      5,
      TOTAL_STEPS,
      `Build Docker image(s) on VPS (${resolvedBuilds.map((b) => b.imageTag).join(", ")})`,
    );
    const buildStart = Date.now();
    const deployAt = new Date().toISOString();
    sshBashInherit(REMOTE_BUILD_SCRIPT, [
      remoteBuildDir,
      Buffer.from(JSON.stringify(resolvedBuilds), "utf8").toString("base64"),
      (CONFIG.buildArgKeys || []).join(","),
      fullSha,
      gitRemote,
      deployAt,
    ]);
    ok(`Docker build completed in ${formatDuration(Date.now() - buildStart)}.`);

    // -----------------------------------------------------------------------
    // [6/7] ATOMIC DEPLOY, HEALTHCHECK, AUTO-ROLLBACK & NGINX RELOAD
    // -----------------------------------------------------------------------
    stepBanner(6, TOTAL_STEPS, "Deploy container(s), verify health & reload Nginx");
    const deployStart = Date.now();
    const deploySpec = {
      remoteDir: CONFIG.remoteDir,
      composeFile: CONFIG.composeFile,
      composeProject: CONFIG.composeProject,
      services: resolvedServices,
      builds: resolvedBuilds,
      deployEnv,
      rollbackEnv,
      infraCompose: CONFIG.infraCompose || null,
      requireExistingEnv: CONFIG.requireExistingEnv !== false,
      requiredRemoteFiles: CONFIG.requiredRemoteFiles || [],
      syncFiles: CONFIG.syncFiles || [],
      health: CONFIG.health,
      noDeps: CONFIG.noDeps !== false,
      nginxContainer: CONFIG.nginxContainer || "",
      keepImages: CONFIG.keepImages || 3,
      fullSha,
      shortSha,
      actor: gitActor,
      localHost: os.hostname(),
      appLabel: CONFIG.composeProject,
    };
    sshBashInherit(REMOTE_DEPLOY_SCRIPT, [
      remoteBuildDir,
      Buffer.from(JSON.stringify(deploySpec), "utf8").toString("base64"),
    ]);
    ok(`VPS deployment completed in ${formatDuration(Date.now() - deployStart)}.`);

    // -----------------------------------------------------------------------
    // [7/7] PUBLIC HTTPS VERIFICATION & CLEANUP
    // -----------------------------------------------------------------------
    stepBanner(7, TOTAL_STEPS, "Verify public HTTPS endpoint & finalize");
    cleanupRemoteBuildDir();
    ok("Cleaned up temporary build context on VPS.");

    if (CONFIG.publicHealthUrl) {
      const publicBody = runCapture("curl", [
        "-fsSL",
        "--max-time",
        "10",
        CONFIG.publicHealthUrl,
      ]);
      ok(`Public endpoint ${CONFIG.publicHealthUrl} -> 200 OK`);
      if (publicBody.startsWith("{")) {
        console.log(c.dim(`  ${publicBody}`));
      } else {
        console.log(c.dim(`  Response size: ${formatBytes(Buffer.byteLength(publicBody))}`));
      }
    }

    const totalMs = Date.now() - startedAt;
    console.log(`\n${c.bold(c.green("================================================================"))}`);
    console.log(c.bold(c.green(`  DEPLOY SUCCESSFUL  |  ${CONFIG.appName}`)));
    console.log(c.bold(c.green("================================================================")));
    console.log(`  Commit:   ${shortSha} (${commitSubject})`);
    console.log(`  Images:   ${resolvedBuilds.map((b) => b.imageTag).join(", ")}`);
    console.log(`  VPS Dir:  ${CONFIG.remoteDir}`);
    console.log(`  Duration: ${formatDuration(totalMs)}`);
    console.log("");
  } catch (error) {
    cleanupRemoteBuildDir();
    fail(error.message || String(error));
  }
}

main();
